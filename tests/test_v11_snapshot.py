"""v1.1 T8：历史考试的班级快照——学生转班 / 升学后，旧考试的班级统计不变；存量回填与不确定记录。"""
import os
import subprocess
import sys
import tempfile
import textwrap

from tests.test_roles import ROOT


def test_class_snapshot_keeps_old_stats():
    data = tempfile.mkdtemp(prefix="hb_snap_")
    script = textwrap.dedent("""
        import time
        from app import db, org, campus, stats, snapshot
        db.conn()
        sid = db.insert("schools", name="快照校", teacher_code="SNP001", created_at=0)
        org.configure(sid, ["senior"], "63")
        c1 = db.insert("classes", school_id=sid, name="高一1班", invite_code="S1", created_at=0, **org.class_fields(sid, grade_no=10))
        c2 = db.insert("classes", school_id=sid, name="高一2班", invite_code="S2", created_at=0, **org.class_fields(sid, grade_no=10))
        stu = {}
        for no, cid in (("A", c1), ("B", c1), ("C", c2)):
            stu[no] = db.insert("students", school_id=sid, class_id=cid, student_no=no, name=no, bind_code="BC" + no)
            campus.record_class_history(stu[no], sid, cid, no, "入学建档")
        e = db.insert("exams", school_id=sid, owner_id=1, class_ids=[c1, c2], title="期中", subject="数学", kind="B", created_at=0)
        sub = {}
        for no, total in (("A", 90), ("B", 70), ("C", 60)):
            sub[no] = db.insert("submissions", exam_id=e, created_at=db.now(), status="done", total=total, max_total=100, published=1)
            s = db.one("SELECT * FROM submissions WHERE id=?", sub[no])
            db.update("submissions", "id=?", (sub[no],), student_id=stu[no], **snapshot.fields_for(s, stu[no]))
        before = {c["name"]: (c["count"], c["avg"]) for c in stats.exam_stats(e)["classes"]}
        prof_b = stats.student_profile(stu["B"])["exams"][0]
        # B 转到 2 班
        time.sleep(0.01)
        db.run("UPDATE students SET class_id=? WHERE id=?", c2, stu["B"])
        campus.record_class_history(stu["B"], sid, c2, "B", "转班")
        after = {c["name"]: (c["count"], c["avg"]) for c in stats.exam_stats(e)["classes"]}
        assert before == after == {"高一1班": (2, 80.0), "高一2班": (1, 60.0)}, (before, after)
        prof_b2 = stats.student_profile(stu["B"])["exams"][0]
        assert (prof_b2["class_avg"], prof_b2["rank"]) == (prof_b["class_avg"], prof_b["rank"]) == (80.0, {"rank": 2, "of": 2})
        # 重新关联同一个学生不改快照；换成别的学生取新学生当前班级
        s = db.one("SELECT * FROM submissions WHERE id=?", sub["B"])
        assert snapshot.fields_for(s, stu["B"]) == {}
        assert snapshot.fields_for(s, stu["C"]) == {"class_id_snapshot": c2, "snapshot_uncertain": 0}

        # 存量回填：清掉快照，按学籍履历回填；没有履历的用当前班级并标记不确定
        db.run("UPDATE submissions SET class_id_snapshot=NULL")
        d = db.insert("students", school_id=sid, class_id=c2, student_no="D", name="D", bind_code="BCD")
        sd = db.insert("submissions", exam_id=e, created_at=db.now(), status="done", total=50, max_total=100, student_id=d)
        snapshot.migrate(db.conn()); snapshot.migrate(db.conn())
        snaps = {r["id"]: (r["class_id_snapshot"], r["snapshot_uncertain"]) for r in db.q("SELECT * FROM submissions")}
        assert snaps[sub["B"]] == (c1, 0) and snaps[sub["A"]] == (c1, 0) and snaps[sd] == (c2, 1), snaps
        assert snapshot.report(sid) == {"uncertain": 1}
        print("OK")
    """)
    r = subprocess.run([sys.executable, "-c", script], cwd=ROOT, env={**os.environ, "DATA_DIR": data},
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 0 and "OK" in r.stdout, r.stderr[-2500:]
