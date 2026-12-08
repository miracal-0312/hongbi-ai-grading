"""v1.1 T21：多选题少选的得分规则——三种规则的用例、单题覆写、修改规则后的重算与留痕。"""
import os
import subprocess
import sys
import tempfile
import textwrap

import pytest

from app import multirule
from app.ai.grading import score_choice
from tests.test_roles import ROOT

Q = {"qtype": "multi", "answer": "ACD", "score": 6}


@pytest.mark.parametrize("rule,full,partial,wrong,empty", [
    ("ratio", 6, 4, 0, 0),        # 选对 2/3 → 4 分
    ("fixed:2", 6, 2, 0, 0),
    ("zero", 6, 0, 0, 0),
])
def test_three_rules(rule, full, partial, wrong, empty):
    q = {**Q, "multi_rule_eff": rule}
    assert score_choice(q, "ACD") == (full, True)
    assert score_choice(q, "AC") == (partial, False)
    assert score_choice(q, "AB") == (wrong, False)          # 有错选
    assert score_choice(q, "ABCD") == (0, False)            # 多选了错误选项
    assert score_choice(q, "") == (empty, False)


def test_normalize_and_effective():
    assert multirule.normalize("fixed:2.0") == "fixed:2"
    assert multirule.normalize({"kind": "fixed", "score": 1.5}) == "fixed:1.5"
    assert multirule.normalize("", allow_empty=True) == ""
    for bad in ("half", "fixed:-1", "fixed:0.3", ""):
        with pytest.raises(ValueError):
            multirule.normalize(bad)
    assert multirule.effective({"multi_rule": "zero"}, {"multi_partial_rule": "fixed:2"}) == "zero"
    assert multirule.effective({"multi_rule": ""}, {"multi_partial_rule": "fixed:2"}) == "fixed:2"
    assert multirule.effective({}, {}) == "ratio"
    assert score_choice({"qtype": "multi", "answer": "AB", "score": 2, "multi_rule_eff": "fixed:5"}, "A") == (2, False)   # 不超过满分


def test_rescore_unpublished_auto_published_on_confirm():
    data = tempfile.mkdtemp(prefix="hb_mr_")
    script = textwrap.dedent("""
        from app import db, multirule
        db.conn()
        e = db.insert("exams", school_id=1, owner_id=1, title="多选", kind="A", created_at=0)
        db.insert("questions", exam_id=e, qno="1", qtype="multi", answer="ACD", score=6, sort=1)
        db.insert("questions", exam_id=e, qno="2", qtype="multi", answer="AB", score=4, sort=2, multi_rule="zero")
        def sub(pub, a1, a2):
            s = db.insert("submissions", exam_id=e, status="done", published=pub, max_total=10, created_at=0)
            for qno, ans, mx in (("1", a1, 6), ("2", a2, 4)):
                from app.ai.grading import score_choice
                sc, ok = score_choice({"qtype": "multi", "answer": "ACD" if qno == "1" else "AB", "score": mx, "multi_rule_eff": "ratio" if qno == "1" else "zero"}, ans)
                db.insert("items", submission_id=s, qno=qno, student_answer=ans, score=sc, max_score=mx, correct=int(ok), score_source="omr")
            from app import pipeline; pipeline.recompute_total(s)
            return s
        s_un, s_pub = sub(0, "AC", "A"), sub(1, "A", "AB")
        tot = lambda s: db.one("SELECT total FROM submissions WHERE id=?", s)["total"]
        assert tot(s_un) == 4 and tot(s_pub) == 6
        db.run("UPDATE exams SET multi_partial_rule='fixed:3' WHERE id=?", e)
        assert multirule.affected(e) == {"unpublished": 1, "published": 1}     # 第 2 题单独设为少选不给分，不受影响
        r = multirule.rescore(e)
        assert r == {"rescored": 1, "published_pending": 1} and tot(s_un) == 3 and tot(s_pub) == 6
        logs = []
        r = multirule.rescore(e, include_published=True, on_change=lambda it, o, n: logs.append((it["qno"], o, n)))
        assert r["rescored"] == 1 and logs == [("1", 2.0, 3.0)] and tot(s_pub) == 7
        assert multirule.affected(e) == {"unpublished": 0, "published": 0}
        # 老师手动改过的分数不被规则重算覆盖
        it = db.one("SELECT id FROM items WHERE submission_id=? AND qno='1'", s_un)
        db.update("items", "id=?", (it["id"],), score=6, score_source="teacher")
        db.run("UPDATE exams SET multi_partial_rule='zero' WHERE id=?", e)
        multirule.rescore(e, include_published=True)
        assert db.one("SELECT score FROM items WHERE id=?", it["id"])["score"] == 6
        print("OK")
    """)
    r = subprocess.run([sys.executable, "-c", script], cwd=ROOT, env={**os.environ, "DATA_DIR": data}, capture_output=True, text=True, timeout=60)
    assert r.returncode == 0 and "OK" in r.stdout, r.stderr[-2500:]
