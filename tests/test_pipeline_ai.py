"""用一个自定义接口（演示扩展方式）跑通 AI 批改分支：按步骤给分、批红落到对应行。"""
import json

import cv2
import numpy as np

from app.ai.providers import ChatResult, Provider, register


@register("fake-teacher")
class FakeTeacher(Provider):
    requires_key = False

    def chat(self, parts, json_mode=False):
        prompt = next(p["text"] for p in parts if p["type"] == "text")
        assert any(p["type"] == "image" for p in parts)          # 支持看图的模型收到了图片
        if "这是解答题" in prompt:
            return ChatResult(json.dumps({"recognized_lines": ["3x-6+4=2x+5", "3x-2x=5-6+4", "x=3"], "student_final_answer": "x=3",
                                          "final_correct": False, "steps": [{"score": 3, "line": 1}, {"score": 0, "line": 2}, {"score": 0, "line": 3}],
                                          "error_type": "计算错误", "error_line": 2, "feedback": "移项变号错了", "confidence": "high"}))
        return ChatResult(json.dumps({"recognized_lines": ["?"], "student_final_answer": "B", "final_correct": True, "steps": [], "confidence": "high"}))


def test_ai_branch_marks_on_lines(tmp_path, monkeypatch):
    from app import db, pipeline
    from app.ai import gateway as G
    from app.demo_synth import B_ANSWERS, B_PAPER, photo, render_b_paper
    from app.vision import io as vio

    import dataclasses
    monkeypatch.setattr(db, "settings", dataclasses.replace(db.settings, data_dir=tmp_path))
    monkeypatch.setattr(db, "_conn", None)
    offline = G.Gateway({}, {"solve": [], "grade": []})
    ai = G.Gateway.from_dict({"models": {"t": {"provider": "fake-teacher", "model": "x"}}, "routes": {"grade": ["t"]}})

    eid = db.insert("exams", title="t", kind="B", rule="steps", created_at=db.now(), grading_mode="ai_assist")
    p, rel = db.new_file("raw", "jpg"); vio.save_jpg(cv2.cvtColor(np.asarray(render_b_paper()), cv2.COLOR_RGB2BGR), p)
    monkeypatch.setattr(G, "gateway", offline)
    pipeline.build_from_original(eid, [rel])
    for q in B_PAPER["questions"]:
        db.update("questions", "exam_id=? AND qno=?", (eid, str(q["qno"])), answer=q["answer"], qtype=q["qtype"],
                  score=q["score"], rubric=q.get("rubric", []))
    monkeypatch.setattr(G, "gateway", ai)
    p, rel = db.new_file("raw", "jpg"); vio.save_jpg(photo(render_b_paper("王芳", B_ANSWERS["王芳"]), seed=2), p)
    sid = db.insert("submissions", exam_id=eid, source_name="x.jpg", raw=[rel], created_at=db.now())
    pipeline.process_submission(sid)
    item = db.one("SELECT * FROM items WHERE submission_id=? AND qno='5'", sid)
    # v1.1 T9：主观题的 AI 结果只是参考分，正式分等老师打分；批红标注在老师打分前不显示
    assert item["score"] is None and item["ai_ref_score"] == 3 and item["subjective"] == 1 and item["marks"] == []
    types = [m["type"] for m in item["pending_marks"]]
    assert types.count("check") == 1 and types.count("cross") == 2 and "wave" in types
    calls = db.q("SELECT * FROM llm_calls WHERE model_name='t'")
    assert calls and all(c["ok"] for c in calls)            # 每次调用都记录了用量


def test_teacher_only_mode_never_calls_ai_for_subjective(tmp_path, monkeypatch):
    """不开双评时，主观题不调用 AI；客观题照常判分。"""
    from app import db, pipeline
    from app.ai import gateway as G
    from app.demo_synth import B_ANSWERS, B_PAPER, photo, render_b_paper
    from app.vision import io as vio
    import dataclasses
    monkeypatch.setattr(db, "settings", dataclasses.replace(db.settings, data_dir=tmp_path))
    monkeypatch.setattr(db, "_conn", None)
    offline = G.Gateway({}, {"solve": [], "grade": []})
    ai = G.Gateway.from_dict({"models": {"t": {"provider": "fake-teacher", "model": "x"}}, "routes": {"grade": ["t"]}})
    eid = db.insert("exams", title="t", kind="B", rule="steps", created_at=db.now(), grading_mode="teacher_only")
    p, rel = db.new_file("raw", "jpg"); vio.save_jpg(cv2.cvtColor(np.asarray(render_b_paper()), cv2.COLOR_RGB2BGR), p)
    monkeypatch.setattr(G, "gateway", offline)
    pipeline.build_from_original(eid, [rel])
    for q in B_PAPER["questions"]:
        db.update("questions", "exam_id=? AND qno=?", (eid, str(q["qno"])), answer=q["answer"], qtype=q["qtype"],
                  score=q["score"], rubric=q.get("rubric", []))
    monkeypatch.setattr(G, "gateway", ai)
    seen = []
    real = pipeline._grade_one
    monkeypatch.setattr(pipeline, "_grade_one", lambda q, *a, **k: (seen.append(q["qtype"]), real(q, *a, **k))[1])
    p, rel = db.new_file("raw", "jpg"); vio.save_jpg(photo(render_b_paper("王芳", B_ANSWERS["王芳"]), seed=2), p)
    sid = db.insert("submissions", exam_id=eid, source_name="x.jpg", raw=[rel], created_at=db.now())
    pipeline.process_submission(sid)
    assert seen and "solve" not in seen
    items = db.q("SELECT * FROM items WHERE submission_id=?", sid)
    subj = [i for i in items if i["subjective"]]
    assert subj and all(i["score"] is None and i["ai_ref_score"] is None for i in subj)
    assert all(i["score"] is not None and i["score_source"] in ("ai", "omr") for i in items if not i["subjective"])
    sub = db.one("SELECT * FROM submissions WHERE id=?", sid)
    assert sub["needs_review"] == 1 and sub["total"] == sum(i["score"] for i in items if not i["subjective"])
