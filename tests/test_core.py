"""核心算法测试：评分规则、答案比较、答题卡识别、试卷对齐与笔迹提取。"""
import cv2
import numpy as np
import pytest

from app.ai.grading import score_choice, score_item
from app.ai.offline import answers_equal, final_from_lines
from app.demo_synth import B_ANSWERS, fill_sheet, photo, render_b_paper
from app.vision import paper, sheet


# ---------------- 评分规则
def test_single_choice():
    q = {"qtype": "choice", "answer": "B", "score": 5}
    assert score_choice(q, "B") == (5, True)
    assert score_choice(q, "C") == (0, False)
    assert score_choice(q, "") == (0, False)


def test_multi_choice_partial_credit():
    q = {"qtype": "multi", "answer": "ACD", "score": 6}
    assert score_choice(q, "ACD") == (6, True)
    assert score_choice(q, "AC") == (4, False)      # 选对 2 个，每个 2 分
    assert score_choice(q, "AB") == (0, False)      # 有错选得 0 分


def test_answer_first_rule_zeroes_steps():
    q = {"qtype": "solve", "score": 12, "answer": "7", "rubric": [{"point": "a", "score": 6}, {"point": "b", "score": 6}]}
    res = {"final_correct": False, "steps": [{"score": 6}, {"score": 6}]}
    assert score_item(q, res, "answer_first")["score"] == 0
    assert score_item(q, res, "steps")["score"] == 12
    res_ok = {"final_correct": True, "steps": [{"score": 6}, {"score": 2.3}]}
    got_partial = score_item(q, res_ok, "answer_first")
    assert got_partial["score"] == 8.5 and got_partial["correct"] is False
    res_full = {"final_correct": True, "steps": [{"score": 6}, {"score": 6}]}
    got_full = score_item(q, res_full, "answer_first")
    assert got_full["score"] == 12 and got_full["correct"] is True


def test_answers_equal():
    assert answers_equal("x = 7", "7")
    assert answers_equal("X=7", "x = 7")
    assert answers_equal("0.5", "1/2")
    assert answers_equal("72", "72 km/h")
    assert not answers_equal("x = 3", "x = 7")
    assert final_from_lines(["v = 180 / 2.5", "答：72"]) == "72"


# ---------------- A 类答题卡
def test_sheet_roundtrip_with_perspective_and_rotation():
    lay = sheet.Layout(choice=4, multi=1, fill=1, solve=(40,))
    _, regions, _ = sheet.build_regions(lay)
    page = sheet.render_pages(lay, 9, s=sheet.CANON_S)[0]
    im = fill_sheet(page, regions, 1, "123456", {"1": "B", "2": "D", "5": "AC"}, {"6": ["42"]})
    shot = photo(im, seed=1, rotate180=True)
    canon, info, err = sheet.normalize_sheet(shot)
    assert canon is not None, err
    assert info == {"exam_id": 9, "page_no": 1, "student_no": ""}
    gray = cv2.cvtColor(canon, cv2.COLOR_BGR2GRAY)
    sid = next(r for r in regions if r["kind"] == "student_id")
    assert sheet.read_student_id(gray, sid["extra"]["digits"]) == ("123456", True)
    got = {r["qno"]: sheet.read_choice(gray, r["extra"]["bubbles"])[0] for r in regions if r["kind"] == "choice"}
    assert got == {"1": "B", "2": "D", "3": "", "4": "", "5": "AC"}


def test_personalized_sheet_qr_contains_student_no():
    lay = sheet.Layout(choice=2, multi=0, fill=0, solve=())
    page = sheet.render_pages(lay, 3, s=sheet.CANON_S, student={"student_no": "202699", "name": "测试"})[0]
    img = cv2.cvtColor(np.asarray(page.convert("RGB")), cv2.COLOR_RGB2BGR)
    canon, info, _ = sheet.normalize_sheet(img)
    assert info["student_no"] == "202699"


def test_markers_missing_returns_error():
    blank = np.full((1200, 900, 3), 255, np.uint8)
    canon, info, err = sheet.normalize_sheet(blank)
    assert canon is None and err


# ---------------- B 类试卷
@pytest.fixture(scope="module")
def template():
    return cv2.cvtColor(np.asarray(render_b_paper()), cv2.COLOR_RGB2BGR)


def test_segment_finds_questions(template):
    regions, qs = paper.segment([template])
    assert [q["qno"] for q in qs] == ["1", "2", "3", "4", "5", "6"]
    assert [q["qtype"] for q in qs][:2] == ["choice", "choice"]


def test_align_and_ink(template):
    regions, _ = paper.segment([template])
    shot = photo(render_b_paper("王芳", B_ANSWERS["王芳"]), seed=4)
    pno, warped, inliers, err = paper.match_and_align(shot, [template])
    assert pno == 1 and inliers > 200 and err < 3
    mask = paper.ink_mask(warped, template)
    lines = {r["qno"]: len(paper.page_ink_lines(mask, r["bbox"])) for r in regions if r["qno"]}
    assert lines == {"1": 1, "2": 1, "3": 1, "4": 1, "5": 3, "6": 2}


def test_unanswered_question_has_no_ink(template):
    regions, _ = paper.segment([template])
    shot = photo(render_b_paper("张伟", B_ANSWERS["张伟"]), seed=6)
    _, warped, _, _ = paper.match_and_align(shot, [template])
    mask = paper.ink_mask(warped, template)
    q6 = next(r for r in regions if r["qno"] == "6")
    assert paper.page_ink_lines(mask, q6["bbox"]) == []
