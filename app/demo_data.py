"""一键生成演示数据（内容均为虚构）：
一所演示学校，含学校管理员、2 名教师、1 个班级、6 名学生（全部已注册）、2 名家长（其中一名绑定了 2 个孩子），
以及一场 A 类答题卡考试、一场 B 类试卷作答考试和模拟拍照的学生答卷。所有演示账号的密码都是 demo123。"""
from __future__ import annotations

import threading
import time

import cv2
import numpy as np

from . import auth, db, pipeline, worker
from .demo_synth import B_ANSWERS, B_PAPER, fill_sheet, photo, render_b_paper
from .vision import io as vio
from .vision import sheet as SH

STUDENTS = [("202601", "李明"), ("202602", "王芳"), ("202603", "张伟"), ("202604", "刘洋"), ("202605", "陈静"), ("202606", "杨帆")]

A_QUESTIONS = {
    "1": dict(stem="已知集合 A={1,2,3}，B={2,3,4}，则 A∩B=（ ）", answer="B", knowledge="集合的运算",
              solution=["解：A∩B 为两集合的公共元素", "∴ A∩B = {2, 3}", "答：选 B"],
              thinking="交集就是两个集合都有的元素，逐个比对即可。", pitfalls="把交集和并集弄混"),
    "2": dict(stem="sin 30° 的值为（ ）", answer="A", knowledge="三角函数的定义",
              solution=["解：sin 30° = 1/2", "答：选 A"], thinking="记住特殊角的三角函数值。", pitfalls="与 cos 30° 混淆"),
    "3": dict(stem="函数 f(x)=2x+1 在 x=3 处的函数值为（ ）", answer="C", knowledge="函数的概念",
              solution=["解：f(3) = 2×3 + 1 = 7", "答：选 C"], thinking="把 x=3 代入解析式。", pitfalls="代入时漏掉常数项"),
    "4": dict(stem="抛物线 y²=8x 的焦点坐标为（ ）", answer="D", knowledge="抛物线",
              solution=["解：y² = 2px，2p = 8，p = 4", "焦点为 (p/2, 0) = (2, 0)", "答：选 D"],
              thinking="化成标准方程 y²=2px，焦点为 (p/2,0)。", pitfalls="把 p 当成焦点横坐标"),
    "5": dict(stem="（多选）下列函数中是奇函数的有（ ）", answer="ACD", knowledge="函数的奇偶性",
              solution=["解：逐个验证 f(−x) = −f(x)", "A、C、D 满足，B 不满足", "答：选 ACD"],
              thinking="奇函数满足 f(−x)=−f(x)，逐项代入检验。", pitfalls="漏选；把偶函数当成奇函数"),
    "6": dict(stem="log₂8 = ______", answer="3", knowledge="对数运算",
              solution=["解：2³ = 8", "∴ log₂8 = 3", "答：3"], thinking="对数是指数的逆运算。", pitfalls="与 8/2 混淆"),
    "7": dict(stem="等差数列 a₁=2，d=3，则 a₅= ______", answer="14", knowledge="等差数列",
              solution=["解：aₙ = a₁ + (n − 1)d", "a₅ = 2 + 4×3 = 14", "答：14"], thinking="直接用通项公式。", pitfalls="把 n−1 写成 n，得到 17"),
    "8": dict(stem="解方程：3(x−2)+4=2x+5", answer="x = 7", knowledge="一元一次方程",
              rubric=[{"point": "正确去括号", "score": 4}, {"point": "正确移项合并", "score": 4}, {"point": "求得 x = 7", "score": 4}],
              solution=["解：去括号得 3x − 6 + 4 = 2x + 5", "移项得 3x − 2x = 5 + 6 − 4", "∴ x = 7", "答：x = 7"],
              thinking="先去括号，再移项、合并同类项。", pitfalls="移项时忘记变号"),
    "9": dict(stem="汽车 2.5 h 匀速行驶 180 km，求速度（km/h）", answer="72", knowledge="函数的应用",
              rubric=[{"point": "写出 v = s/t", "score": 4}, {"point": "正确代入", "score": 4}, {"point": "结果 72", "score": 4}],
              solution=["解：v = s / t", "= 180 ÷ 2.5", "= 72（km/h）", "答：速度为 72 km/h"],
              thinking="速度 = 路程 ÷ 时间。", pitfalls="用乘法代替除法"),
}

A_ANSWERS = {
    "202601": ({"1": "B", "2": "A", "3": "C", "4": "D", "5": "ACD"}, {"6": ["3"], "7": ["14"], "8": ["3x - 6 + 4 = 2x + 5", "3x - 2x = 5 + 6 - 4", "x = 7"], "9": ["v = 180 / 2.5", "v = 72"]}),
    "202602": ({"1": "B", "2": "C", "3": "C", "5": "AC"}, {"6": ["3"], "7": ["17"], "8": ["3x - 6 + 4 = 2x + 5", "x = 3"], "9": ["v = 180 / 2.5", "v = 72"]}),
    "202603": ({"1": "A", "2": "A", "3": "C", "4": "B", "5": "AB"}, {"6": ["4"], "7": ["14"], "8": ["3x - 2 + 4 = 2x + 5", "x = 3"], "9": ["v = 180 x 2.5", "v = 450"]}),
    "202604": ({"1": "B", "2": "A", "3": "D", "4": "D", "5": "ACD"}, {"6": ["3"], "7": ["14"], "8": ["3x - 6 + 4 = 2x + 5", "3x - 2x = 5 + 6 - 4", "x = 7"], "9": []}),
}

B_EXTRA = {
    1: ("A∩B 是两个集合的公共元素。", "与并集混淆"), 2: ("代入 x=3 计算。", "漏加常数项"),
    3: ("先算 2³ = 8，再加 1。", "把 2³ 算成 6"), 4: ("用通项公式 aₙ=a₁+(n−1)d。", "把 n−1 写成 n"),
    5: ("先去括号，再移项、合并同类项。", "移项不变号"), 6: ("速度 = 路程 ÷ 时间。", "用乘法代替除法"),
}


def _save_raw(img: np.ndarray) -> str:
    path, rel = db.new_file("raw", "jpg")
    vio.save_jpg(img, path)
    return rel


DEMO_PASSWORD = "demo123"
DEMO_ACCOUNTS = [
    ("学校管理员", "demo_admin"), ("数学教师 王老师", "demo_teacher"), ("物理教师 赵老师", "demo_teacher2"),
    ("学生 李明", "s202601"), ("学生 王芳", "s202602"), ("家长（绑定李明、王芳两个孩子）", "demo_parent"), ("家长（绑定张伟）", "demo_parent2"),
]


def create_demo() -> dict:
    if db.one("SELECT id FROM schools WHERE name LIKE '【演示】%'"):
        raise ValueError("演示学校已经存在")
    pw = DEMO_PASSWORD
    with db.tx():
        school = db.insert("schools", name="【演示】红笔实验中学", teacher_code=auth.new_code(6, "schools", "teacher_code"), created_at=db.now())
        from . import org, people, subjects
        org.configure(school, list(org.STAGES), "63")   # 演示学校按十二年一贯制开通全部学部
        auth.create_user("admin", "demo_admin", pw, "教务处 周主任", school)
        t1 = auth.create_user("teacher", "demo_teacher", pw, "王老师", school)
        t2 = auth.create_user("teacher", "demo_teacher2", pw, "赵老师", school)
        cls = db.insert("classes", school_id=school, name="高三（1）班", invite_code=auth.new_code(6, "classes", "invite_code"), created_at=db.now(), **org.class_fields(school, grade_no=12))
        from . import staffing
        with staffing.track(school, None, "演示数据", class_ids=[cls]):
            db.insert("class_teachers", class_id=cls, user_id=t1, subject="数学", is_head=1)
            db.insert("class_teachers", class_id=cls, user_id=t2, subject="物理", is_head=0)
        stu = {}
        coh = people.cohort_of_class(db.one("SELECT * FROM classes WHERE id=?", cls))
        db.run("UPDATE classes SET cohort=?, class_no=1 WHERE id=?", coh, cls)
        for no, name in STUDENTS:
            uid = auth.create_user("student", f"s{no}", pw, name, school)
            stu[name] = db.insert("students", school_id=school, class_id=cls, user_id=uid, student_no=no, name=name,
                                  bind_code=auth.new_code(8, "students", "bind_code"), cohort=coh)
        p1 = auth.create_user("parent", "demo_parent", pw, "李女士", None, "138****0001")
        p2 = auth.create_user("parent", "demo_parent2", pw, "张先生", None, "138****0002")
        for pid, name, rel in ((p1, "李明", "母亲"), (p1, "王芳", "母亲"), (p2, "张伟", "父亲")):
            people.link_parent(pid, stu[name], rel, "code")
    sids = []

    # ---- A 类：标准答题卡
    ea = db.insert("exams", school_id=school, owner_id=t1, class_ids=[cls], title="数学单元测试（答题卡）", subject="数学", subject_id=subjects.id_of(school, "数学"),
                   kind="A", rule="answer_first", grading_mode="ai_assist", created_at=db.now())
    pipeline.setup_sheet(ea, {"choice": 4, "multi": 1, "fill": 2, "solve": [44, 32]})
    for qno, d in A_QUESTIONS.items():
        db.update("questions", "exam_id=? AND qno=?", (ea, qno), **{k: v for k, v in d.items()})
    exam = pipeline.load_exam(ea)
    lay = SH.Layout.from_dict(exam["layout"])
    blank = SH.render_pages(lay, ea, s=SH.CANON_S)[0]
    names = dict(STUDENTS)
    for i, (no, (ch, tx)) in enumerate(A_ANSWERS.items()):
        im = fill_sheet(blank, exam["regions"], 1, no, ch, tx, name=names[no], seed=i)
        raw = _save_raw(photo(im, seed=10 + i, rotate180=(i == 2)))
        sids.append(db.insert("submissions", exam_id=ea, source_name=f"答题卡扫描_{i + 1}.jpg", raw=[raw], created_at=db.now()))

    # ---- B 类：在试卷上作答
    eb = db.insert("exams", school_id=school, owner_id=t1, class_ids=[cls], title="数学周测（试卷作答）", subject="数学", subject_id=subjects.id_of(school, "数学"),
                   kind="B", rule="answer_first", grading_mode="ai_assist", created_at=db.now())
    tmpl = cv2.cvtColor(np.asarray(render_b_paper()), cv2.COLOR_RGB2BGR)
    pipeline.build_from_original(eb, [_save_raw(tmpl)])
    for q in B_PAPER["questions"]:
        th, pf = B_EXTRA[q["qno"]]
        db.update("questions", "exam_id=? AND qno=?", (eb, str(q["qno"])), qtype=q["qtype"], score=q["score"], answer=q["answer"],
                  rubric=q.get("rubric", []), solution=q.get("solution", [f"答：{q['answer']}"]), knowledge=q["knowledge"],
                  stem=" ".join(q["lines"]),
                  thinking=th, pitfalls=pf)
    db.update("exams", "id=?", (eb,), status="ready", status_msg="演示试卷：已自动切题，答案已录入")
    for i, (name, ans) in enumerate(B_ANSWERS.items()):
        raw = _save_raw(photo(render_b_paper(name, ans, seed=i), seed=30 + i))
        sids.append(db.insert("submissions", exam_id=eb, source_name=f"{name}.jpg", raw=[raw], created_at=db.now()))

    # ---- 待阅卷的考试：主观题等老师打分，第 5、6 题按份数分给王老师和赵老师（体验阅卷任务、快速打分、进度看板）
    ec = db.insert("exams", school_id=school, owner_id=t1, class_ids=[cls], title="数学月考（待阅卷）", subject="数学", subject_id=subjects.id_of(school, "数学"),
                   kind="B", rule="steps", grading_mode="ai_assist", created_at=db.now())
    pipeline.build_from_original(ec, [_save_raw(tmpl)])
    for q in B_PAPER["questions"]:
        th, pf = B_EXTRA[q["qno"]]
        db.update("questions", "exam_id=? AND qno=?", (ec, str(q["qno"])), qtype=q["qtype"], score=q["score"], answer=q["answer"],
                  rubric=q.get("rubric", []), solution=q.get("solution", [f"答：{q['answer']}"]), knowledge=q["knowledge"],
                  stem=" ".join(q["lines"]), thinking=th, pitfalls=pf)
    db.update("exams", "id=?", (ec,), status="ready", status_msg="演示：主观题待老师打分")
    pending = []
    for i, (name, ans) in enumerate(B_ANSWERS.items()):
        raw = _save_raw(photo(render_b_paper(name, ans, seed=i + 5), seed=50 + i))
        pending.append(db.insert("submissions", exam_id=ec, source_name=f"{name}_月考.jpg", raw=[raw], created_at=db.now()))

    for sid in sids + pending:
        worker.enqueue(pipeline.process_submission, sid)
    threading.Thread(target=_publish_when_done, args=(sids,), daemon=True).start()
    threading.Thread(target=_assign_when_done, args=(ec, pending, t1, t2), daemon=True).start()
    return {"school_id": school, "exams": [ea, eb, ec], "submissions": len(sids) + len(pending), "password": pw,
            "accounts": [{"who": w, "login": l} for w, l in DEMO_ACCOUNTS]}


def _demo_teacher_grades(sid: int) -> None:
    """演示数据：模拟出卷老师逐题确认主观题分数（采用 AI 参考分；没有参考分的按 0 分），记为老师打分。

    只用于生成演示数据；真实考试的主观题必须由老师在复核页或按题复核页打分（v1.1 T9）。
    """
    from . import scoring
    sub = db.one("SELECT s.id, e.owner_id, e.id AS exam_id FROM submissions s JOIN exams e ON e.id=s.exam_id WHERE s.id=?", sid)
    rub = {q["qno"]: q.get("rubric") or [] for q in db.q("SELECT qno, rubric FROM questions WHERE exam_id=?", sub["exam_id"])}
    for it in db.q("SELECT * FROM items WHERE submission_id=? AND subjective=1 AND score IS NULL", sid):
        sc = float(it["ai_ref_score"] or 0)
        mx = float(it["max_score"] or 0)
        steps = it.get("ai_ref_steps") or None
        if steps and len(steps) != len(rub.get(it["qno"]) or []):
            steps = None
        db.update("items", "id=?", (it["id"],), score=sc, correct=int(mx > 0 and sc >= mx), step_scores=steps or [],
                  feedback=it.get("ai_ref_comment") or "", reviewed=1, **scoring.teacher_fields(sub["owner_id"]),
                  marks=pipeline.retick_marks(it.get("pending_marks") or [], sc, mx, steps, rub.get(it["qno"])))
    pipeline.recompute_total(sid)


def _assign_when_done(eid: int, sids: list[int], t1: int, t2: int, timeout: float = 600) -> None:
    """演示：待阅卷考试批改完成后，把解答题按份数分给两位老师（不发布、不代打分）。"""
    from . import gradework
    t0 = time.time()
    while time.time() - t0 < timeout:
        rows = db.q(f"SELECT status FROM submissions WHERE id IN ({','.join('?' * len(sids))})", *sids)
        if all(r["status"] in ("done", "error") for r in rows):
            e = db.one("SELECT * FROM exams WHERE id=?", eid)
            for q in db.q("SELECT qno FROM questions WHERE exam_id=? AND qtype='solve'", eid):
                try:
                    gradework.distribute(e, str(q["qno"]), [t1, t2], t1)
                except ValueError:
                    pass
            from . import campus
            campus.notify(t2, "grading_task", "阅卷任务：数学月考（待阅卷）", "王老师把解答题的一部分答卷分给了你，请在“阅卷任务”里打分。",
                          f"#/exam/{eid}/qgrade", e["school_id"])
            return
        time.sleep(1)


def _publish_when_done(sids: list[int], timeout: float = 600) -> None:
    """演示数据批改完成后自动发布，方便直接体验学生端。"""
    t0 = time.time()
    while time.time() - t0 < timeout:
        rows = db.q(f"SELECT id, status FROM submissions WHERE id IN ({','.join('?' * len(sids))})", *sids)
        if all(r["status"] in ("done", "error") for r in rows):
            for r in rows:
                if r["status"] == "done":
                    _demo_teacher_grades(r["id"])
                    db.update("submissions", "id=? AND student_id IS NOT NULL", (r["id"],), published=1)
            return
        time.sleep(1)
