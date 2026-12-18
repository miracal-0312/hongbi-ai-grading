"""批改流水线：预处理 → 版式适配（A 答题卡 / B 试卷）→ 题型路由判分 → 批红 → 入库。"""
from __future__ import annotations

import logging
import re
import traceback

import cv2
import numpy as np

from . import candidates, db, scoring, snapshot
from .ai import prompts
from .ai.gateway import LLMError
from .ai import gateway as gw
from .ai.offline import ocr_lines
from .ai.grading import score_item
from .ai.offline import grade_offline
from .vision import io as vio
from .vision import paper, sheet
from .vision.marks import box_ink_lines

log = logging.getLogger("hongbi.pipeline")


# ---------------------------------------------------------------- 数据读取
def load_exam(exam_id: int) -> dict:
    exam = db.one("SELECT * FROM exams WHERE id=?", exam_id)
    if not exam:
        raise ValueError("考试不存在")
    exam["pages"] = db.q("SELECT * FROM template_pages WHERE exam_id=? ORDER BY page_no", exam_id)
    exam["regions"] = db.q("SELECT * FROM regions WHERE exam_id=?", exam_id)
    exam["questions"] = db.q("SELECT * FROM questions WHERE exam_id=? ORDER BY sort, CAST(qno AS INTEGER)", exam_id)
    from . import multirule
    for q in exam["questions"]:
        q["multi_rule_eff"] = multirule.effective(q, exam)       # v1.1 T21：多选题少选规则
    return exam


def save_questions(exam_id: int, qs: list[dict], keep_existing: bool = True) -> None:
    old = {q["qno"]: q for q in db.q("SELECT * FROM questions WHERE exam_id=?", exam_id)} if keep_existing else {}
    with db.tx():
        db.run("DELETE FROM questions WHERE exam_id=?", exam_id)
        for i, q in enumerate(qs):
            base = old.get(str(q["qno"]), {})
            merged = {**base, **{k: v for k, v in q.items() if v not in (None, "")}}
            db.insert("questions", exam_id=exam_id, qno=str(q["qno"]), qtype=merged.get("qtype", "solve"),
                      score=float(merged.get("score") or 0), stem=merged.get("stem", ""), answer=merged.get("answer", ""),
                      rubric=merged.get("rubric") or [], solution=merged.get("solution") or [],
                      thinking=merged.get("thinking", ""), pitfalls=merged.get("pitfalls", ""),
                      knowledge=merged.get("knowledge", ""), ai_generated=int(merged.get("ai_generated") or 0), sort=i,
                      multi_rule=merged.get("multi_rule") or "", score_step=float(merged.get("score_step") or 0))


def save_regions(exam_id: int, regions: list[dict]) -> None:
    with db.tx():
        db.run("DELETE FROM regions WHERE exam_id=?", exam_id)
        for r in regions:
            db.insert("regions", exam_id=exam_id, page_no=r["page_no"], qno=str(r.get("qno") or ""), kind=r["kind"],
                      bbox=r["bbox"], extra=r.get("extra") or {})


# ---------------------------------------------------------------- 建卷
def setup_sheet(exam_id: int, layout: dict) -> None:
    """A 类：按版式生成答题卡模板、区域和题目骨架。"""
    exam = db.one("SELECT * FROM exams WHERE id=?", exam_id)
    lay = sheet.Layout.from_dict({**layout, "title": layout.get("title") or f"{exam['title']} 答题卡"})
    npages, regions, qs = sheet.build_regions(lay)
    imgs = sheet.render_pages(lay, exam_id, s=sheet.CANON_S)
    old_imgs = [r["image"] for r in db.q("SELECT image FROM template_pages WHERE exam_id=?", exam_id)]
    with db.tx():
        db.run("DELETE FROM template_pages WHERE exam_id=?", exam_id)
    for i, im in enumerate(imgs, start=1):
        path, rel = db.new_file("tpl", "jpg")
        im.convert("RGB").save(path, quality=90)
        db.insert("template_pages", exam_id=exam_id, page_no=i, image=rel, width=im.width, height=im.height)
        db.register_file(rel, "tpl", exam_id=exam_id)
    db.cleanup_files(old_imgs)                  # 重新生成答题卡后删除旧模板图
    save_regions(exam_id, regions)
    save_questions(exam_id, qs)
    db.update("exams", "id=?", (exam_id,), layout={**layout, "title": lay.title}, status="ready", status_msg=f"答题卡共 {npages} 页")


def _safe_int(val, default: int = 0) -> int:
    try:
        return int(val)
    except (TypeError, ValueError):
        return default


def build_from_original(exam_id: int, raw_rels: list[str]) -> None:
    """上传原卷后：（B 类）原卷作为模板并自动切题；AI 读题、解题、生成解析。"""
    tok_s = tok_d = None
    try:
        exam = load_exam(exam_id)
        tok_s = gw.current_school.set(exam.get("school_id"))
        from . import org
        tok_d = gw.current_division.set(org.division_id_of_classes(exam.get("class_ids") or []))
        pages = [vio.read_img(db.file_abs(r)) for r in raw_rels]
        db.update("exams", "id=?", (exam_id,), status="building", status_msg="正在识别题目…")
        regions, seg_qs = paper.segment(pages)
        if exam["kind"] == "B":
            old_imgs = [r["image"] for r in db.q("SELECT image FROM template_pages WHERE exam_id=?", exam_id)]
            with db.tx():
                db.run("DELETE FROM template_pages WHERE exam_id=?", exam_id)
            for i, (img, rel) in enumerate(zip(pages, raw_rels), start=1):
                db.insert("template_pages", exam_id=exam_id, page_no=i, image=rel, width=img.shape[1], height=img.shape[0])
                db.register_file(rel, "tpl", exam_id=exam_id)
            db.cleanup_files([x for x in old_imgs if x not in raw_rels])   # 重新上传原卷后删除旧原卷图
            save_regions(exam_id, regions)
            save_questions(exam_id, seg_qs, keep_existing=False)
        else:
            # A 类：原卷只用来读题解题，题号与答题卡对应
            existing = {q["qno"] for q in exam["questions"]}
            for q in seg_qs:
                if q["qno"] in existing:
                    db.update("questions", "exam_id=? AND qno=?", (exam_id, q["qno"]), stem=q["stem"])
        if not seg_qs:
            db.update("exams", "id=?", (exam_id,), status="ready" if exam["kind"] == "A" else "draft",
                      status_msg="没有识别到题号，请检查原卷是否清晰，或手动添加题目和区域")
            return
        if not gw.gateway.enabled("solve"):
            db.update("exams", "id=?", (exam_id,), status="ready",
                      status_msg=f"识别到 {len(seg_qs)} 道题。没有配置解题模型（离线模式），请手动填写答案")
            return
        exam = load_exam(exam_id)
        qmap = {q["qno"]: q for q in exam["questions"]}
        done = 0
        for r in regions:
            q = qmap.get(r["qno"])
            if not q:
                continue
            db.update("exams", "id=?", (exam_id,), status_msg=f"AI 正在解第 {q['qno']} 题（{done}/{len(seg_qs)}）…")
            crop = vio.crop_norm(pages[r["page_no"] - 1], r["bbox"], pad=0.004)
            try:
                res = gw.gateway.ask_json("solve", prompts.build_key_prompt(q.get("stem", ""), q["qtype"], q["score"], _stage_subject(exam)),
                                          vio.to_jpeg_b64(crop), text_fallback=q.get("stem", ""))
            except LLMError as e:
                log.warning("build key q%s failed: %s", q["qno"], e)
                continue
            qtype = res.get("qtype") if res.get("qtype") in ("choice", "multi", "fill", "solve") else q["qtype"]
            if exam["kind"] == "A":
                qtype = q["qtype"]  # 答题卡版式已确定题型
            def _sfloat(val, d=0.0):
                import math as _m
                try:
                    x = float(val or 0)
                    return max(0.0, x) if _m.isfinite(x) else d
                except (TypeError, ValueError):
                    return d
            rub = [{"point": str(x.get("point", ""))[:300], "score": _sfloat(x.get("score"))}
                   for x in (res.get("rubric") or [])[:30] if isinstance(x, dict)]
            db.update("questions", "exam_id=? AND qno=?", (exam_id, q["qno"]), qtype=qtype,
                      stem=str(res.get("question_text") or q.get("stem", ""))[:3000],
                      answer=str(res.get("answer") or "")[:500], rubric=rub,
                      solution=[str(x)[:500] for x in (res.get("solution_lines") or [])[:40]],
                      thinking=str(res.get("thinking") or "")[:2000], pitfalls=str(res.get("pitfalls") or "")[:1000],
                      knowledge=str(res.get("knowledge") or "")[:300], ai_generated=1)
            done += 1
        db.update("exams", "id=?", (exam_id,), status="ready",
                  status_msg=f"识别到 {len(seg_qs)} 道题，AI 已解答 {done} 道。答案由 AI 生成，请老师审核")
    except Exception as e:  # noqa: BLE001
        log.error("build failed: %s\n%s", e, traceback.format_exc())
        db.update("exams", "id=?", (exam_id,), status="draft", status_msg=f"处理失败：{e}")
    finally:
        if tok_s is not None:
            gw.current_school.reset(tok_s)
        if tok_d is not None:
            gw.current_division.reset(tok_d)


# ---------------------------------------------------------------- 批红标注
def _mark(page_no, typ, x, y, text="", w=0.0, h=0.0):
    return {"page_no": page_no, "type": typ, "x": round(x, 5), "y": round(y, 5), "w": round(w, 5), "h": round(h, 5), "text": text}


def make_marks(q: dict, region: dict, lines: list, res: dict, sc: dict, unanswered: bool) -> list[dict]:
    p = region["page_no"]
    x, y, w, h = region["bbox"]
    full = float(q.get("score") or 0)
    marks = []
    if region["kind"] == "choice" and region.get("extra", {}).get("bubbles"):   # A 类选择题
        cy = y + h / 2
        marks.append(_mark(p, "check" if sc["correct"] else ("half" if sc["score"] > 0 else "cross"), x + w + 0.012, cy))
        if not sc["correct"]:
            marks.append(_mark(p, "text", x + w + 0.03, cy, f"正确：{q.get('answer', '')}"))
        return marks
    marks.append(_mark(p, "score", x + w - 0.012, y + 0.012, f"{sc['score']:g}"))
    if unanswered:
        marks.append(_mark(p, "cross", x + 0.06, y + min(h / 2, 0.03)))
        marks.append(_mark(p, "text", x + 0.08, y + min(h / 2, 0.03), "未作答"))
        return marks
    if not lines:
        return marks
    if q["qtype"] in ("choice", "multi", "fill"):
        ln = lines[-1]
        typ = "check" if sc["correct"] else ("half" if sc["score"] > 0 else "cross")
        marks.append(_mark(p, typ, ln[0] + ln[2] + 0.024, ln[1] + ln[3] / 2))
        if not sc["correct"] and q.get("answer"):
            marks.append(_mark(p, "text", ln[0] + ln[2] + 0.045, ln[1] + ln[3] / 2, f"正确：{q['answer']}"))
        return marks
    rubric = q.get("rubric") or []
    placed = False
    per_line: dict[int, int] = {}                                    # 同一行有多个得分点时依次往右排，避免图标重叠
    for i, st in enumerate(res.get("steps") or []):
        if i >= len(rubric) or not isinstance(st, dict):
            continue
        li = _safe_int(st.get("line"), 0)
        if 1 <= li <= len(lines):
            ln = lines[li - 1]
            got, mx = sc["step_scores"][i] if i < len(sc["step_scores"]) else 0, float(rubric[i].get("score") or 0)
            typ = "check" if got >= mx and mx > 0 else ("half" if got > 0 else "cross")
            k = per_line.get(li, 0)
            per_line[li] = k + 1
            m = _mark(p, typ, ln[0] + ln[2] + 0.024 + k * 0.032, ln[1] + ln[3] / 2)
            m["step"] = i                                           # 记录对应的得分点，老师改步骤分时同步改卷面
            marks.append(m)
            placed = True
    el = _safe_int(res.get("error_line"), 0)
    if not sc["correct"] and 1 <= el <= len(lines):
        ln = lines[el - 1]
        marks.append(_mark(p, "wave", ln[0], ln[1] + ln[3] + 0.002, w=ln[2]))
    if not placed:
        ln = lines[-1]
        typ = "check" if sc["correct"] and sc["score"] >= full else ("half" if sc["score"] > 0 else "cross")
        marks.append(_mark(p, typ, ln[0] + ln[2] + 0.024, ln[1] + ln[3] / 2))
    return marks


# ---------------------------------------------------------------- 批改
def _identify(exam: dict, qr_student: str, omr_student: str, source_name: str) -> tuple[int | None, str]:
    """只在本场考试适用班级的学生里查找：二维码学号 → 学号涂卡 → 文件名中的学号或姓名。"""
    cids = exam.get("class_ids") or []
    if not cids:
        return None, ""
    pool = db.q(f"SELECT id, student_no, name FROM students WHERE class_id IN ({','.join('?' * len(cids))})", *cids)
    by_no = {s["student_no"]: s["id"] for s in pool}
    # v1.1 T6：有考号名单时，号码先当考号查（统考各科考号不同，但都归到同一个学生档案）
    for num, how in ((qr_student, "qr_exam_no"), (omr_student if omr_student and "?" not in omr_student else "", "omr_exam_no")):
        stid = candidates.lookup(exam, num) if num else None
        if stid:
            return stid, how
    if qr_student and qr_student in by_no:
        return by_no[qr_student], "qr"
    if omr_student and "?" not in omr_student and omr_student in by_no:
        return by_no[omr_student], "omr"
    stem = re.sub(r"\.[a-z0-9]+$", "", source_name or "", flags=re.I)
    for s in sorted(pool, key=lambda x: -len(x["name"] or "")):
        if (s["student_no"] and s["student_no"] in stem) or (s["name"] and s["name"] in stem):
            return s["id"], "filename"
    return None, ""


def _stage_subject(exam: dict) -> str:
    """提示词里的“学段+学科”：按考试第一个班级所在学部（小学 / 初中 / 高中），找不到时只给学科名。"""
    subj = exam.get("subject") or "数学"
    cids = exam.get("class_ids") or []
    if isinstance(cids, str):
        import json as _j
        try:
            cids = _j.loads(cids)
        except ValueError:
            cids = []
    if cids:
        c = db.one("SELECT division FROM classes WHERE id=?", cids[0])
        if c and c.get("division") in ("小学", "初中", "高中"):
            return c["division"] + subj
    return subj


def _grade_one(q: dict, crop: np.ndarray, ink_img: np.ndarray, exam: dict) -> dict:
    if gw.gateway.enabled("grade"):
        return gw.gateway.ask_json("grade", prompts.grade_prompt(q, _stage_subject(exam), exam["rule"]), vio.to_jpeg_b64(crop),
                                   text_fallback=lambda: "\n".join(ocr_lines(ink_img)))
    return grade_offline(q, ink_img)


def process_submission(sid: int) -> None:
    with db.tx() as c:
        sub = db.one("SELECT * FROM submissions WHERE id=?", sid)
        if not sub or sub.get("status") != "queued":
            return
        gen = int(sub.get("pipeline_gen") or 1)
        cur = c.execute(
            "UPDATE submissions SET status='processing', status_msg='正在识别…' WHERE id=? AND status='queued' AND COALESCE(pipeline_gen,1)=?",
            (sid, gen),
        )
        if cur.rowcount != 1:
            return
    # 重新批改时，旧的对齐页和切题小图会被新生成的替换，批改成功后删除
    old_files = [p_.get("image") for p_ in (sub.get("pages") or []) if isinstance(p_, dict)]
    old_files += [r["crop"] for r in db.q("SELECT crop FROM items WHERE submission_id=? AND crop!=''", sid)]
    new_files: list[str] = []
    for r_ in sub.get("raw") or []:
        db.register_file(r_, "raw", submission_id=sid)
    tok_s = tok_d = None
    try:
        exam = load_exam(sub["exam_id"])
        tok_s = gw.current_school.set(exam.get("school_id"))
        from . import org
        tok_d = gw.current_division.set(org.division_id_of_classes(exam.get("class_ids") or []))
        if not exam["pages"]:
            raise ValueError("这场考试还没有模板（A 类请先生成答题卡，B 类请先上传原卷）")
        issues: list[str] = []
        page_imgs: dict[int, np.ndarray] = {}
        ink_masks: dict[int, np.ndarray] = {}
        pages_out = []
        qr_student, omr_student = "", ""
        templates = [vio.read_img(db.file_abs(p["image"])) for p in exam["pages"]]
        for k, rel in enumerate(sub["raw"], start=1):
            img = vio.read_img(db.file_abs(rel))
            for iss in vio.quality_issues(img):
                issues.append(f"第 {k} 张：{iss}")
            if exam["kind"] == "A":
                canon, info, err = sheet.normalize_sheet(img)
                if canon is None:
                    issues.append(f"第 {k} 张：{err}")
                    continue
                if info and info["exam_id"] != exam["id"]:
                    issues.append(f"第 {k} 张：二维码显示不是本场考试的答题卡")
                pno = info["page_no"] if info else next((p["page_no"] for p in exam["pages"] if p["page_no"] not in page_imgs), k)
                if info and info.get("student_no"):
                    qr_student = info["student_no"]
                page_imgs[pno] = canon
                err_px = 0.0
            else:
                pno, warped, inliers, err_px = paper.match_and_align(img, templates)
                if warped is None or inliers < 40:
                    issues.append(f"第 {k} 张：无法与原卷对齐（请检查是否拍全、是否为本场试卷）")
                    continue
                if err_px > 6:
                    issues.append(f"第 {k} 张：对齐误差较大（{err_px:.1f} 像素）")
                page_imgs[pno] = warped
                ink_masks[pno] = paper.ink_mask(warped, templates[pno - 1])
                info = sheet.parse_qr(sheet.read_qr(warped))
                if info and info.get("student_no"):
                    qr_student = info["student_no"]
            path, prel = db.new_file("pages", "jpg")
            new_files.append(prel)
            db.register_file(prel, "page", submission_id=sid)
            vio.save_jpg(page_imgs[pno], path)
            pages_out.append({"page_no": pno, "image": prel, "align_error": round(float(err_px), 2)})
        pages_out.sort(key=lambda p: p["page_no"])
        missing = [p["page_no"] for p in exam["pages"] if p["page_no"] not in page_imgs]
        if missing and pages_out:
            issues.append(f"缺少第 {'、'.join(map(str, missing))} 页，这些页上的题目无法批改")
        if not pages_out:
            raise ValueError("；".join(issues) or "没有可用的页面")

        if exam["kind"] == "A" and 1 in page_imgs:
            idr = next((r for r in exam["regions"] if r["kind"] == "student_id"), None)
            if idr:
                omr_student, _ = sheet.read_student_id(cv2.cvtColor(page_imgs[1], cv2.COLOR_BGR2GRAY), idr["extra"]["digits"])
        student_id, how = (sub["student_id"], "manual") if sub["student_id"] else _identify(exam, qr_student, omr_student, sub["source_name"])
        if not student_id:
            issues.append("没有识别出学生，请在复核页手动选择" + (f"（学号涂卡识别为 {omr_student}）" if omr_student else ""))
        elif db.one("SELECT id FROM submissions WHERE exam_id=? AND student_id=? AND id!=?", exam["id"], student_id, sid):
            issues.append("这名学生在本场考试已有另一份答卷，请核对是否重复上传（统计时只计最新的一份）")

        regions_by_q: dict[str, dict] = {}
        for r in exam["regions"]:
            if r["qno"] and r["qno"] not in regions_by_q:
                regions_by_q[r["qno"]] = r
        staged: list[dict] = []
        total, max_total, review = 0.0, 0.0, bool(issues)
        nq = len(exam["questions"])
        for qi, q in enumerate(exam["questions"], start=1):
            db.update("submissions", "id=?", (sid,), status_msg=f"正在批改第 {q['qno']} 题（{qi}/{nq}）")
            max_total += float(q["score"] or 0)
            r = regions_by_q.get(q["qno"])
            base = dict(submission_id=sid, qno=q["qno"], max_score=float(q["score"] or 0))
            # 缺页、缺答案时：主观题同样等老师打分（正式分留空）
            miss = {"subjective": 1, "score": None, "score_source": "", "correct": 0, "step_scores": [], "marks": [], "pending_marks": []} if scoring.is_subjective(q.get("qtype")) else {"subjective": 0, "score": 0, "score_source": "ai", "correct": 0, "step_scores": [], "marks": [], "pending_marks": []}
            if not r or r["page_no"] not in page_imgs:
                staged.append({**base, **miss, "crop": "", "recognized": "", "student_answer": "", "step_comments": [],
                               "error_location": "", "ai_ref_score": None, "ai_ref_steps": [], "ai_ref_comment": "",
                               "needs_review": 1, "reviewed": 0, "graded_by": None, "graded_at": None, "confidence": "low",
                               "feedback": "缺少这道题所在的页面或作答区域", "error_type": ""})
                review = True
                continue
            img = page_imgs[r["page_no"]]
            res: dict = {}
            lines: list = []
            unanswered = False
            crop_rel = ""
            # v1.1 T9：主观题只有双评时才调用 AI，且结果只作参考；不开双评时不调用 AI，等老师打分
            subj = scoring.is_subjective(q.get("qtype"))
            use_ai = not subj or (exam.get("grading_mode") or "teacher_only") == "ai_assist"
            if not q.get("answer"):
                if not (exam["kind"] == "A" and r["kind"] == "choice"):
                    crop = vio.crop_norm(img, r["bbox"], pad=0.004)
                    cpath, crop_rel = db.new_file("crops", "jpg")
                    new_files.append(crop_rel)
                    db.register_file(crop_rel, "crop", submission_id=sid)
                    vio.save_jpg(crop, cpath)
                staged.append({**base, **miss, "crop": crop_rel, "recognized": "", "student_answer": "", "step_comments": [],
                               "error_location": "", "ai_ref_score": None, "ai_ref_steps": [], "ai_ref_comment": "",
                               "needs_review": 1, "reviewed": 0, "graded_by": None, "graded_at": None, "confidence": "low",
                               "feedback": "这道题还没有标准答案，无法批改", "error_type": ""})
                review = True
                continue
            if exam["kind"] == "A" and r["kind"] == "choice":
                sel, amb, _ = sheet.read_choice(cv2.cvtColor(img, cv2.COLOR_BGR2GRAY), r["extra"]["bubbles"])
                res = {"recognized_lines": [sel or "（未涂）"], "student_final_answer": sel,
                       "confidence": "low" if amb else "high"}
                unanswered = not sel
            else:
                if exam["kind"] == "A":
                    mask, lines = box_ink_lines(img, r["bbox"], sheet.CANON_S)
                else:
                    mask = ink_masks[r["page_no"]]
                    lines = paper.page_ink_lines(mask, r["bbox"])
                crop = vio.crop_norm(img, r["bbox"], pad=0.004)
                cpath, crop_rel = db.new_file("crops", "jpg")
                new_files.append(crop_rel)
                db.register_file(crop_rel, "crop", submission_id=sid)
                vio.save_jpg(crop, cpath)
                if not lines:
                    unanswered = True
                    res = {"recognized_lines": [], "student_final_answer": "", "final_correct": False,
                           "error_type": "未作答", "feedback": "这道题没有作答。", "confidence": "high"}
                elif not use_ai:
                    res = {"recognized_lines": [], "student_final_answer": "", "confidence": "high"}
                else:
                    ink_img = vio.crop_norm(paper.ink_only(img, mask), r["bbox"], pad=0.004)
                    try:
                        res = _grade_one(q, crop, ink_img, exam)
                    except LLMError as e:
                        res = {"recognized_lines": [], "student_final_answer": "", "final_correct": False,
                               "feedback": f"AI 批改失败：{e}", "confidence": "low"}
            sc = score_item(q, res, exam["rule"]) if not unanswered else {"score": 0.0, "correct": False, "step_scores": [0.0] * len(q.get("rubric") or [])}
            conf = str(res.get("confidence") or "medium").lower()
            needs = conf == "low" or bool(res.get("_fill_mismatch"))
            review = review or needs
            marks = make_marks(q, r, lines, res, sc, unanswered)
            comments = [str((s or {}).get("comment", ""))[:300] for s in (res.get("steps") or [])[:30] if isinstance(s, dict)]
            if unanswered and r["kind"] == "choice":
                res.setdefault("error_type", "未作答")
                res.setdefault("feedback", "这道题没有填涂。")
            raw_et = str(res.get("error_type") or "")
            valid_et = raw_et if raw_et in prompts.ERROR_TYPES else ""
            common = dict(recognized="\n".join(str(x)[:300] for x in (res.get("recognized_lines") or [])[:60])[:4000],
                          student_answer=str(res.get("student_final_answer") or "")[:500], step_comments=comments,
                          error_location=str(res.get("error_location") or "")[:300],
                          confidence=conf if conf in ("high", "medium", "low") else "medium", crop=crop_rel,
                          reviewed=0, graded_by=None, graded_at=None)
            if subj:
                # 主观题：正式分留空；双评时 AI 结果只写参考分；批红标注等老师打分后再按老师的分数显示
                ai_ok = use_ai and (unanswered or bool(res.get("recognized_lines") or res.get("steps") or res.get("feedback")))
                staged.append({**base, **common, "score": None, "correct": 0, "step_scores": [], "subjective": 1, "score_source": "",
                               "ai_ref_score": sc["score"] if ai_ok else None, "ai_ref_steps": sc["step_scores"] if ai_ok else [],
                               "ai_ref_comment": str(res.get("feedback") or "")[:2000] if ai_ok else ("未检测到作答，请老师确认" if unanswered else ""),
                               "feedback": "", "error_type": valid_et if ai_ok else ("未作答" if unanswered else ""),
                               "needs_review": 1, "marks": [], "pending_marks": marks})
                review = True
            else:
                staged.append({**base, **common, "ai_ref_score": None, "ai_ref_steps": [], "ai_ref_comment": "", "pending_marks": [],
                               "score": sc["score"], "correct": int(sc["correct"]), "step_scores": sc["step_scores"], "subjective": 0,
                               "score_source": "omr" if (exam["kind"] == "A" and r["kind"] == "choice") else "ai",
                               "feedback": str(res.get("feedback") or ("回答正确。" if sc["correct"] else ""))[:2000],
                               "error_type": valid_et or ("无错误" if sc["correct"] else ""),
                               "needs_review": int(needs), "marks": marks})
                total += sc["score"]
        # 单事务原子提交：校验答卷仍存在且处于本次 processing 代次，防止过期/迟到的后台任务覆盖新批改或人工改分
        stale_abort = False
        with db.tx():
            cur_sub = db.one("SELECT id, status, pipeline_gen FROM submissions WHERE id=?", sid)
            if not cur_sub or cur_sub.get("status") != "processing" or int(cur_sub.get("pipeline_gen") or 1) != gen:
                stale_abort = True
            else:
                existing_ids = {r_["qno"]: r_["id"] for r_ in db.q("SELECT id, qno FROM items WHERE submission_id=?", sid)}
                kept_qnos = set()
                for row_data in staged:
                    qno_ = row_data["qno"]
                    kept_qnos.add(qno_)
                    if qno_ in existing_ids:
                        upd = {k_: v_ for k_, v_ in row_data.items() if k_ not in ("submission_id", "qno")}
                        db.update("items", "id=?", (existing_ids[qno_],), **upd)
                    else:
                        db.insert("items", **row_data)
                obsolete = [iid for qn, iid in existing_ids.items() if qn not in kept_qnos]
                if obsolete:
                    db.run(f"DELETE FROM items WHERE id IN ({','.join('?' * len(obsolete))})", *obsolete)
                db.update("submissions", "id=?", (sid,), status="done", status_msg="", pages=pages_out, total=total,
                          max_total=max_total, needs_review=int(review), issues=issues, student_id=student_id, identify=how,
                          **snapshot.fields_for(sub, student_id))
        if stale_abort:
            log.warning("submission %s stale pipeline gen=%s discarded without writing", sid, gen)
            db.cleanup_files(new_files)
            return
        db.cleanup_files([f for f in old_files if f and f not in set(new_files)])
    except Exception as e:  # noqa: BLE001
        log.error("submission %s failed: %s\n%s", sid, e, traceback.format_exc())
        db.update("submissions", "id=?", (sid,), status="error", status_msg=str(e))
        db.cleanup_files(new_files)
    finally:
        if tok_s is not None:
            gw.current_school.reset(tok_s)
        if tok_d is not None:
            gw.current_division.reset(tok_d)


def _tick(got: float, mx: float) -> str:
    return "check" if mx > 0 and got >= mx else ("half" if got > 0 else "cross")


def retick_marks(marks: list, score: float, max_score: float, step_scores: list | None, rubric: list | None) -> list:
    """老师改分后同步卷面批红：分数文字、✓/✗/半对图标；改为满分时去掉错误波浪线和“正确：…”提示。"""
    full = max_score > 0 and score >= max_score
    out = []
    for m in marks or []:
        m = dict(m)
        t = m.get("type")
        if t == "score":
            m["text"] = f"{score:g}"
        elif t in ("check", "half", "cross"):
            if "step" in m and step_scores and rubric and m["step"] < len(step_scores) and m["step"] < len(rubric):
                m["type"] = _tick(float(step_scores[m["step"]] or 0), float(rubric[m["step"]].get("score") or 0))
            else:
                m["type"] = _tick(score, max_score)
        elif full and (t == "wave" or (t == "text" and str(m.get("text", "")).startswith("正确："))):
            continue
        out.append(m)
    return out


def recompute_total(sid: int) -> None:
    """总分只计正式分（主观题没有老师分数时不计）；有待复核或待老师打分的题时标记需要复核。"""
    items = db.q("SELECT score, needs_review, reviewed, subjective, score_source FROM items WHERE submission_id=?", sid)
    total = sum(scoring.official_score(i) or 0 for i in items)
    pending = any(i["needs_review"] and not i["reviewed"] for i in items) or any(scoring.official_score(i) is None for i in items)
    db.update("submissions", "id=?", (sid,), total=total, needs_review=int(pending))
