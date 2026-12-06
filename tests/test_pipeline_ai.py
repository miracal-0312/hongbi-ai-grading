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

    eid = db.insert("exams", title="t", kind="B", rule="steps", created_at=db.now())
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
    assert item["score"] == 3
    types = [m["type"] for m in item["marks"]]
    assert types.count("check") == 1 and types.count("cross") == 2 and "wave" in types
    calls = db.q("SELECT * FROM llm_calls WHERE model_name='t'")
    assert calls and all(c["ok"] for c in calls)            # 每次调用都记录了用量
