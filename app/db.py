"""SQLite 存储。原型用 SQLite 足够；正式部署可以换成 PostgreSQL（表结构保持一致）。

坐标约定：所有区域坐标（bbox）都是相对“模板页”的比例坐标 [x, y, w, h]，取值 0~1。
学生答卷页对齐到模板页之后，同一套坐标即可直接使用。
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from .config import settings

SCHEMA = """
CREATE TABLE IF NOT EXISTS schools (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL,
  teacher_code TEXT UNIQUE NOT NULL,                 -- 教师注册用的学校邀请码
  status TEXT DEFAULT 'active',                      -- active / disabled
  created_at REAL
);
CREATE TABLE IF NOT EXISTS users (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  school_id INTEGER,                                 -- 平台管理员、家长为空
  role TEXT NOT NULL CHECK (role IN ('super','admin','teacher','student','parent')),
  login TEXT UNIQUE NOT NULL,
  password_hash TEXT NOT NULL,
  name TEXT NOT NULL,
  phone TEXT DEFAULT '',
  status TEXT DEFAULT 'active',                      -- active / disabled
  can_teach INTEGER DEFAULT 0,                       -- 学校负责人是否兼任教师（teacher 默认为 1）
  token_version INTEGER DEFAULT 0,                   -- 修改密码后递增，使旧令牌失效
  last_login_ip TEXT DEFAULT '',                     -- 最近一次成功登录 IP
  last_login_at REAL DEFAULT 0,                      -- 最近一次成功登录时间
  created_at REAL
);
CREATE TABLE IF NOT EXISTS classes (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  school_id INTEGER NOT NULL,
  division TEXT DEFAULT '',                          -- 学部：小学 / 初中 / 高中
  name TEXT NOT NULL, grade TEXT DEFAULT '',
  invite_code TEXT UNIQUE NOT NULL,                  -- 学生、教师入班邀请码
  archived INTEGER DEFAULT 0,                        -- 毕业/历史班级归档（保留历史成绩）
  strict_roster INTEGER DEFAULT 0,                   -- 1：仅允许预导入名单内学生注册（S-1 ③）
  created_at REAL
);
CREATE TABLE IF NOT EXISTS class_teachers (
  class_id INTEGER, user_id INTEGER, subject TEXT DEFAULT '', is_head INTEGER DEFAULT 0,
  PRIMARY KEY (class_id, user_id)
);
CREATE TABLE IF NOT EXISTS staff_roles (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  school_id INTEGER NOT NULL,
  user_id INTEGER NOT NULL,
  role_type TEXT NOT NULL,                           -- principal / division_head / grade_head / subject_lead
  division TEXT DEFAULT '',                          -- 小学 / 初中 / 高中
  grade TEXT DEFAULT '',                             -- 如 高三
  subject TEXT DEFAULT '',                           -- 如 数学（仅 subject_lead）
  created_at REAL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_staff_role_uniq
  ON staff_roles(school_id, user_id, role_type, division, grade, subject);
CREATE INDEX IF NOT EXISTS idx_staff_role_user ON staff_roles(user_id);
CREATE TABLE IF NOT EXISTS students (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  school_id INTEGER NOT NULL,
  class_id INTEGER,
  user_id INTEGER UNIQUE,                            -- 学生账号；为空表示还没注册
  student_no TEXT NOT NULL,
  name TEXT NOT NULL,
  bind_code TEXT UNIQUE NOT NULL,                    -- 家长绑定码
  UNIQUE (school_id, student_no)
);
CREATE TABLE IF NOT EXISTS parent_links (
  parent_id INTEGER, student_id INTEGER, relation TEXT DEFAULT '家长', created_at REAL,
  PRIMARY KEY (parent_id, student_id)
);
CREATE TABLE IF NOT EXISTS exams (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  school_id INTEGER, owner_id INTEGER,               -- 所属学校、创建教师
  class_ids TEXT DEFAULT '[]',                       -- 适用班级
  title TEXT NOT NULL,
  subject TEXT DEFAULT '数学',
  kind TEXT NOT NULL CHECK (kind IN ('A','B')),     -- A：标准答题卡；B：在试卷上作答
  rule TEXT DEFAULT 'answer_first',                  -- answer_first：答案错记 0 分；steps：按步骤给分
  layout TEXT DEFAULT '{}',                          -- A 类答题卡版式参数
  status TEXT DEFAULT 'draft',                       -- draft / building / ready
  status_msg TEXT DEFAULT '',
  created_at REAL
);
CREATE TABLE IF NOT EXISTS template_pages (
  exam_id INTEGER, page_no INTEGER, image TEXT, width INTEGER, height INTEGER,
  PRIMARY KEY (exam_id, page_no)
);
CREATE TABLE IF NOT EXISTS regions (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  exam_id INTEGER, page_no INTEGER, qno TEXT, kind TEXT,  -- kind: student_id / choice / fill / solve / name
  bbox TEXT, extra TEXT DEFAULT '{}'                      -- extra：选择题选项气泡坐标等
);
CREATE TABLE IF NOT EXISTS questions (
  exam_id INTEGER, qno TEXT, qtype TEXT,            -- qtype: choice / multi / fill / solve
  score REAL DEFAULT 5, stem TEXT DEFAULT '',
  answer TEXT DEFAULT '',                           -- 选择题如 "B"、多选如 "ACD"；填空/解答为最终答案
  rubric TEXT DEFAULT '[]',                         -- [{point, score}]
  solution TEXT DEFAULT '[]',                       -- 标准手写解答（逐行）
  thinking TEXT DEFAULT '',                         -- 解题思路
  pitfalls TEXT DEFAULT '',                         -- 易错点
  knowledge TEXT DEFAULT '',                        -- 知识点
  ai_generated INTEGER DEFAULT 0,
  sort INTEGER DEFAULT 0,
  PRIMARY KEY (exam_id, qno)
);
CREATE TABLE IF NOT EXISTS submissions (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  exam_id INTEGER, student_id INTEGER, source_name TEXT,
  status TEXT DEFAULT 'queued',     -- queued / processing / done / error
  status_msg TEXT DEFAULT '',
  pages TEXT DEFAULT '[]',          -- 对齐后的页面图片 [{page_no, image, align_error}]
  total REAL, max_total REAL,
  needs_review INTEGER DEFAULT 0,
  issues TEXT DEFAULT '[]',         -- 处理中发现的问题（拍照质量、对齐失败、未识别学生等）
  published INTEGER DEFAULT 0,
  identify TEXT DEFAULT '',         -- 学生识别方式：qr / omr / filename / manual
  raw TEXT DEFAULT '[]',            -- 上传的原始页面图片
  student_read_at REAL DEFAULT 0,   -- 学生首次查看已发布试卷的时间
  parent_ack_at REAL DEFAULT 0,     -- 家长已阅签字时间
  parent_ack_by TEXT DEFAULT '',    -- 签字家长姓名与关系
  parent_ack_note TEXT DEFAULT '',  -- 家长签字留言
  created_at REAL
);
CREATE TABLE IF NOT EXISTS wrong_mastery (
  student_id INTEGER NOT NULL,
  item_id INTEGER NOT NULL,
  mastered INTEGER DEFAULT 1,
  updated_at REAL,
  PRIMARY KEY (student_id, item_id)
);
CREATE TABLE IF NOT EXISTS items (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  submission_id INTEGER, qno TEXT,
  recognized TEXT DEFAULT '', student_answer TEXT DEFAULT '',
  score REAL DEFAULT 0, max_score REAL DEFAULT 0,
  correct INTEGER DEFAULT 0,
  step_scores TEXT DEFAULT '[]', step_comments TEXT DEFAULT '[]',
  feedback TEXT DEFAULT '', error_type TEXT DEFAULT '', error_location TEXT DEFAULT '',
  confidence TEXT DEFAULT 'high', needs_review INTEGER DEFAULT 0, reviewed INTEGER DEFAULT 0,
  marks TEXT DEFAULT '[]',          -- 批红标注 [{page_no, type, x, y, w, h, text}]
  crop TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS llm_calls (
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, school_id INTEGER, task TEXT, model_name TEXT, model TEXT, ok INTEGER,
  latency_ms INTEGER, input_tokens INTEGER, output_tokens INTEGER, cost REAL, error TEXT
);
CREATE TABLE IF NOT EXISTS sessions (token TEXT PRIMARY KEY, user_id INTEGER, token_version INTEGER, created_at REAL, expires_at REAL);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT, updated_at REAL, updated_by INTEGER);
CREATE TABLE IF NOT EXISTS audit_logs (
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL,
  user_id INTEGER, user_name TEXT, role TEXT,       -- 操作人（平台管理员代管学校时记录真实身份）
  school_id INTEGER,                                 -- 操作涉及的学校
  action TEXT, target TEXT, detail TEXT, ip TEXT, ok INTEGER DEFAULT 1
);
CREATE TABLE IF NOT EXISTS terms (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  school_id INTEGER NOT NULL,
  name TEXT NOT NULL,
  start_date TEXT DEFAULT '',
  end_date TEXT DEFAULT '',
  is_current INTEGER DEFAULT 0,
  archived INTEGER DEFAULT 0,
  created_at REAL
);
CREATE INDEX IF NOT EXISTS idx_terms_school ON terms(school_id);
CREATE TABLE IF NOT EXISTS school_settings (
  school_id INTEGER PRIMARY KEY,
  config TEXT DEFAULT '{}',
  updated_at REAL,
  updated_by INTEGER
);
CREATE TABLE IF NOT EXISTS student_class_history (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  student_id INTEGER NOT NULL,
  term_id INTEGER,
  class_id INTEGER,
  class_name TEXT DEFAULT '',
  student_no TEXT DEFAULT '',
  reason TEXT DEFAULT '',
  created_at REAL
);
CREATE INDEX IF NOT EXISTS idx_stu_hist ON student_class_history(student_id);
CREATE TABLE IF NOT EXISTS exam_groups (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  school_id INTEGER NOT NULL,
  term_id INTEGER,
  title TEXT NOT NULL,
  kind TEXT DEFAULT 'monthly',                       -- monthly / midterm / final / mock
  division TEXT DEFAULT '',
  grade TEXT DEFAULT '',
  created_by INTEGER,
  created_at REAL
);
CREATE INDEX IF NOT EXISTS idx_exam_groups_school ON exam_groups(school_id, term_id);
CREATE TABLE IF NOT EXISTS exam_graders (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  exam_id INTEGER NOT NULL,
  user_id INTEGER NOT NULL,
  scope_type TEXT DEFAULT 'questions',               -- all / questions / classes
  scope_values TEXT DEFAULT '[]',
  created_at REAL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_exam_grader_uniq ON exam_graders(exam_id, user_id, scope_type);
CREATE TABLE IF NOT EXISTS regrade_requests (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  school_id INTEGER NOT NULL,
  exam_id INTEGER NOT NULL,
  submission_id INTEGER NOT NULL,
  item_id INTEGER NOT NULL,
  qno TEXT DEFAULT '',
  requester_id INTEGER NOT NULL,
  requester_role TEXT DEFAULT '',
  reason TEXT DEFAULT '',
  status TEXT DEFAULT 'pending',                     -- pending / approved / rejected
  reply TEXT DEFAULT '',
  handler_id INTEGER,
  created_at REAL,
  handled_at REAL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_regrade_exam ON regrade_requests(exam_id, status);
CREATE INDEX IF NOT EXISTS idx_regrade_req ON regrade_requests(requester_id);
CREATE TABLE IF NOT EXISTS notifications (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id INTEGER NOT NULL,
  school_id INTEGER,
  kind TEXT DEFAULT 'info',
  title TEXT NOT NULL,
  body TEXT DEFAULT '',
  link TEXT DEFAULT '',
  read_at REAL DEFAULT 0,
  created_at REAL
);
CREATE INDEX IF NOT EXISTS idx_notif_user ON notifications(user_id, read_at);
CREATE TABLE IF NOT EXISTS knowledge_points (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  school_id INTEGER NOT NULL,
  division TEXT DEFAULT '',
  subject TEXT NOT NULL,
  name TEXT NOT NULL,
  created_at REAL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_kp_uniq ON knowledge_points(school_id, division, subject, name);
CREATE INDEX IF NOT EXISTS idx_audit_ts ON audit_logs(ts);
-- 文件归属索引：/files/ 鉴权时按路径直接定位答卷或考试，不再全表扫描
CREATE TABLE IF NOT EXISTS file_refs (path TEXT PRIMARY KEY, kind TEXT, submission_id INTEGER, exam_id INTEGER);
CREATE INDEX IF NOT EXISTS idx_items_crop ON items(crop);
CREATE INDEX IF NOT EXISTS idx_tpl_image ON template_pages(image);
-- 教师任教履历（v1.0.3）：班主任 / 学科任课岗位的每一段任期；end_ts=0 表示仍在任
CREATE TABLE IF NOT EXISTS teacher_positions (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  school_id INTEGER NOT NULL,
  user_id INTEGER NOT NULL,
  class_id INTEGER NOT NULL,
  position TEXT NOT NULL,                            -- head / subject
  subject TEXT DEFAULT '',
  start_ts REAL, start_reason TEXT DEFAULT '', start_by INTEGER,
  end_ts REAL DEFAULT 0, end_reason TEXT DEFAULT '', end_by INTEGER
);
CREATE INDEX IF NOT EXISTS idx_tpos_user ON teacher_positions(user_id, end_ts);
CREATE INDEX IF NOT EXISTS idx_tpos_class ON teacher_positions(class_id, end_ts);
-- 班级改名历史（升学结转等）：旧考试按考试时间显示当时的班级名称
CREATE TABLE IF NOT EXISTS class_history (id INTEGER PRIMARY KEY AUTOINCREMENT, class_id INTEGER, name TEXT, grade TEXT,
  until_ts REAL, reason TEXT);
CREATE INDEX IF NOT EXISTS idx_class_history ON class_history(class_id, until_ts);
-- 学年升学结转记录（防重复执行、支持撤销）
CREATE TABLE IF NOT EXISTS promotions (id INTEGER PRIMARY KEY AUTOINCREMENT, school_id INTEGER, division TEXT, grad_year TEXT,
  snapshot TEXT, user_id INTEGER, created_at REAL, undone_at REAL DEFAULT 0);
CREATE INDEX IF NOT EXISTS idx_items_sub ON items(submission_id);
CREATE INDEX IF NOT EXISTS idx_sub_exam ON submissions(exam_id);
CREATE INDEX IF NOT EXISTS idx_sub_student ON submissions(student_id);
CREATE INDEX IF NOT EXISTS idx_students_class ON students(class_id);
CREATE INDEX IF NOT EXISTS idx_exams_school ON exams(school_id);
-- 学部（v1.1 T1）：每校按配置开通，每个学段最多一个；grade_min/grade_max 为该学部覆盖的数字年级
CREATE TABLE IF NOT EXISTS school_divisions (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  school_id INTEGER NOT NULL,
  stage TEXT NOT NULL,                               -- primary / junior / senior
  name TEXT NOT NULL,                                -- 小学 / 初中 / 高中
  grade_min INTEGER NOT NULL, grade_max INTEGER NOT NULL,
  sort INTEGER DEFAULT 0,
  enabled INTEGER DEFAULT 1,
  created_at REAL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_division_stage ON school_divisions(school_id, stage);
-- 全校统一学科表（v1.1 T15）
CREATE TABLE IF NOT EXISTS subjects (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  school_id INTEGER NOT NULL,
  name TEXT NOT NULL,
  stages TEXT DEFAULT '',                            -- 适用学段：primary,junior,senior
  is_elective INTEGER DEFAULT 0,                     -- 高中再选科目（赋分对象）
  sort INTEGER DEFAULT 0,
  enabled INTEGER DEFAULT 1,
  origin TEXT DEFAULT 'manual',                      -- default / manual / migrate
  needs_review INTEGER DEFAULT 0,                    -- 迁移时认不出、自动新建的学科，待学校确认合并或保留
  created_at REAL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_subject_name ON subjects(school_id, name);
CREATE TABLE IF NOT EXISTS subject_aliases (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  school_id INTEGER NOT NULL,
  alias TEXT NOT NULL,
  subject_id INTEGER NOT NULL,
  source TEXT DEFAULT 'manual',                      -- migrate / rename / merge / manual
  created_at REAL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_subject_alias ON subject_aliases(school_id, alias);
-- 成绩展示与合规策略（v1.1 T2）：学校（0,0）→ 学部（division_id,0）→ 年级（division_id,grade_no），每级只存覆写项
CREATE TABLE IF NOT EXISTS policy_configs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  school_id INTEGER NOT NULL,
  division_id INTEGER NOT NULL DEFAULT 0,
  grade_no INTEGER NOT NULL DEFAULT 0,
  config TEXT DEFAULT '{}',
  updated_at REAL,
  updated_by INTEGER
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_policy_scope ON policy_configs(school_id, division_id, grade_no);
-- 职务任期履历（v1.1 T16）：任命、撤销职务、办理离职时写入
CREATE TABLE IF NOT EXISTS staff_role_history (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  school_id INTEGER NOT NULL,
  user_id INTEGER NOT NULL,
  role_type TEXT NOT NULL,
  division TEXT DEFAULT '', grade TEXT DEFAULT '', subject TEXT DEFAULT '',
  start_ts REAL, end_ts REAL DEFAULT 0,
  appointed_by INTEGER, ended_by INTEGER, end_reason TEXT DEFAULT '',
  created_at REAL
);
CREATE INDEX IF NOT EXISTS idx_role_history ON staff_role_history(school_id, user_id);
"""

JSON_FIELDS = {
    "class_ids", "layout", "extra", "bbox", "rubric", "solution", "pages",
    "step_scores", "step_comments", "marks", "raw", "issues", "scope_values", "config", "owner_exclude", "former_nos", "ai_ref_steps", "pending_marks",
}

_lock = threading.RLock()
_conn: sqlite3.Connection | None = None


def data_path(*parts: str) -> Path:
    p = settings.data_dir.joinpath(*parts)
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def new_file(prefix: str, ext: str) -> tuple[Path, str]:
    """返回（绝对路径，对外 URL 相对路径）。文件名随机，不可猜测。"""
    name = f"{prefix}/{uuid.uuid4().hex}.{ext}"
    return data_path("files", name), f"files/{name}"


def file_abs(rel: str) -> Path:
    return settings.data_dir / rel


def cleanup_files(paths: list[str] | set[str]) -> int:
    """安全删除不再被数据库引用的磁盘图片文件（仅限 data/files 目录内）。"""
    cands = sorted({str(p).lstrip("/") for p in paths if p and str(p).lstrip("/").startswith("files/")})
    if not cands:
        return 0
    files_root = (settings.data_dir / "files").resolve()
    removed = 0
    for rel in cands:
        # 检查是否仍有其他记录引用该图片
        if (
            one("SELECT 1 AS x FROM template_pages WHERE image=?", rel)
            or one("SELECT 1 AS x FROM items WHERE crop=?", rel)
            or one("SELECT 1 AS x FROM submissions WHERE pages LIKE ? OR raw LIKE ?", f"%{rel}%", f"%{rel}%")
        ):
            continue
        try:
            fp = (settings.data_dir / rel).resolve()
            run("DELETE FROM file_refs WHERE path=?", rel)
            if files_root in fp.parents and fp.is_file():
                fp.unlink(missing_ok=True)
                removed += 1
        except OSError:
            pass
    return removed


def register_file(rel: str, kind: str, submission_id: int | None = None, exam_id: int | None = None) -> None:
    """登记图片归属（/files/ 鉴权用）：kind = raw / page / crop / tpl。"""
    if rel:
        run("INSERT OR REPLACE INTO file_refs (path, kind, submission_id, exam_id) VALUES (?,?,?,?)", rel, kind, submission_id, exam_id)


def class_name_at(class_id: int, ts: float, current: str | None = None) -> str | None:
    """班级在某个时间点的名称（升学结转改名前的考试显示当时的班名）。"""
    h = one("SELECT name FROM class_history WHERE class_id=? AND until_ts>? ORDER BY until_ts ASC LIMIT 1", class_id, ts or 0)
    return h["name"] if h else current


def infer_division(grade: str | None) -> str:
    """按年级名自动推断学部（小学 / 初中 / 高中）。"""
    g = str(grade or "").strip()
    if not g:
        return ""
    if "高" in g:
        return "高中"
    if "初" in g or any(x in g for x in ("七", "八", "九", "7", "8", "9")):
        return "初中"
    if "小" in g or any(x in g for x in ("一", "二", "三", "四", "五", "六", "1", "2", "3", "4", "5", "6")):
        return "小学"
    return ""


def conn() -> sqlite3.Connection:
    global _conn
    with _lock:
        if _conn is None:
            settings.data_dir.mkdir(parents=True, exist_ok=True)
            _conn = sqlite3.connect(settings.data_dir / "hongbi.db", check_same_thread=False, isolation_level=None)
            _conn.row_factory = sqlite3.Row
            _conn.execute("PRAGMA journal_mode=WAL")
            _conn.execute("PRAGMA synchronous=NORMAL")
            _conn.execute("PRAGMA busy_timeout=15000")
            _conn.executescript(SCHEMA)
            # 平滑迁移旧库
            if "is_head" not in {r["name"] for r in _conn.execute("PRAGMA table_info(class_teachers)")}:
                _conn.execute("ALTER TABLE class_teachers ADD COLUMN is_head INTEGER DEFAULT 0")
            _conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_class_head ON class_teachers(class_id) WHERE is_head=1")
            cls_cols = {r["name"] for r in _conn.execute("PRAGMA table_info(classes)")}
            if "division" not in cls_cols:
                _conn.execute("ALTER TABLE classes ADD COLUMN division TEXT DEFAULT ''")
            if "archived" not in cls_cols:
                _conn.execute("ALTER TABLE classes ADD COLUMN archived INTEGER DEFAULT 0")
            if "strict_roster" not in cls_cols:
                _conn.execute("ALTER TABLE classes ADD COLUMN strict_roster INTEGER DEFAULT 0")
            for row in _conn.execute("SELECT id, grade FROM classes WHERE COALESCE(division,'')='' AND COALESCE(grade,'')!=''").fetchall():
                div = infer_division(row["grade"])
                if div:
                    _conn.execute("UPDATE classes SET division=? WHERE id=?", (div, row["id"]))
            usr_cols = {r["name"] for r in _conn.execute("PRAGMA table_info(users)")}
            if "can_teach" not in usr_cols:
                _conn.execute("ALTER TABLE users ADD COLUMN can_teach INTEGER DEFAULT 0")
                _conn.execute("UPDATE users SET can_teach=1 WHERE role='teacher'")
            if "last_login_ip" not in usr_cols:
                _conn.execute("ALTER TABLE users ADD COLUMN last_login_ip TEXT DEFAULT ''")
            if "last_login_at" not in usr_cols:
                _conn.execute("ALTER TABLE users ADD COLUMN last_login_at REAL DEFAULT 0")
            if "must_change_password" not in usr_cols:
                _conn.execute("ALTER TABLE users ADD COLUMN must_change_password INTEGER DEFAULT 0")
            if "login_alert" not in usr_cols:
                _conn.execute("ALTER TABLE users ADD COLUMN login_alert TEXT DEFAULT ''")
            ex_cols0 = {r["name"] for r in _conn.execute("PRAGMA table_info(exams)")}
            if "owner_exclude" not in ex_cols0:   # 出卷人已调离、不能再访问的班级（跨班考试）
                _conn.execute("ALTER TABLE exams ADD COLUMN owner_exclude TEXT DEFAULT '[]'")
            # 任教履历：给现有任教关系补一段“在任”记录（起始时间未知，记为迁移时间）
            if not _conn.execute("SELECT 1 FROM teacher_positions LIMIT 1").fetchone():
                import time as _t
                _now = _t.time()
                for r in _conn.execute("""SELECT ct.class_id, ct.user_id, ct.subject, ct.is_head, c.school_id
                                          FROM class_teachers ct JOIN classes c ON c.id=ct.class_id""").fetchall():
                    if r["is_head"]:
                        _conn.execute("INSERT INTO teacher_positions (school_id, user_id, class_id, position, subject, start_ts, start_reason, end_ts) VALUES (?,?,?,?,?,?,?,0)",
                                      (r["school_id"], r["user_id"], r["class_id"], "head", "", _now, "系统迁移"))
                    for sj in {x.strip() for x in str(r["subject"] or "").replace("，", ",").replace("、", ",").replace("/", ",").replace("；", ",").replace(";", ",").split(",") if x.strip()}:
                        _conn.execute("INSERT INTO teacher_positions (school_id, user_id, class_id, position, subject, start_ts, start_reason, end_ts) VALUES (?,?,?,?,?,?,?,0)",
                                      (r["school_id"], r["user_id"], r["class_id"], "subject", sj, _now, "系统迁移"))
            ses_cols = {r["name"] for r in _conn.execute("PRAGMA table_info(sessions)")}
            if "last_seen" not in ses_cols:   # 闲置自动退出：最后一次有操作的时间
                _conn.execute("ALTER TABLE sessions ADD COLUMN last_seen REAL DEFAULT 0")
            if "remember" not in ses_cols:   # 勾选“保持登录”：Cookie 长期有效、不受闲置退出限制
                _conn.execute("ALTER TABLE sessions ADD COLUMN remember INTEGER DEFAULT 0")
            stu_cols = {r["name"] for r in _conn.execute("PRAGMA table_info(students)")}
            if "activation_code" not in stu_cols:
                _conn.execute("ALTER TABLE students ADD COLUMN activation_code TEXT DEFAULT ''")
            # 给还没注册的学生补发注册激活码（班级开启“仅限名单内学生注册”时需要）
            import secrets as _sec
            _alpha = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
            for row in _conn.execute("SELECT id FROM students WHERE user_id IS NULL AND COALESCE(activation_code,'')=''").fetchall():
                _conn.execute("UPDATE students SET activation_code=? WHERE id=?", ("".join(_sec.choice(_alpha) for _ in range(6)), row["id"]))
            sub_cols = {r["name"] for r in _conn.execute("PRAGMA table_info(submissions)")}
            for col, ddl in (
                ("student_read_at", "REAL DEFAULT 0"),
                ("parent_ack_at", "REAL DEFAULT 0"),
                ("parent_ack_by", "TEXT DEFAULT ''"),
                ("parent_ack_note", "TEXT DEFAULT ''"),
            ):
                if col not in sub_cols:
                    _conn.execute(f"ALTER TABLE submissions ADD COLUMN {col} {ddl}")
            # 为尚无 staff_roles 的旧学校管理员补齐校长（principal）岗位
            for row in _conn.execute(
                "SELECT id, school_id FROM users WHERE role='admin' AND school_id IS NOT NULL "
                "AND NOT EXISTS (SELECT 1 FROM staff_roles sr WHERE sr.user_id=users.id AND sr.school_id=users.school_id)"
            ).fetchall():
                _conn.execute(
                    "INSERT OR IGNORE INTO staff_roles (school_id, user_id, role_type, division, grade, subject, created_at) "
                    "VALUES (?, ?, 'principal', '', '', '', ?)",
                    (row["school_id"], row["id"], now()),
                )
            # v1.0 教务底座平滑迁移：学籍状态、学期、联考批次、盲评、协批审计
            stu_cols = {r["name"] for r in _conn.execute("PRAGMA table_info(students)")}
            if "enroll_status" not in stu_cols:
                _conn.execute("ALTER TABLE students ADD COLUMN enroll_status TEXT DEFAULT 'active'")
            # 学籍状态精简为 在读 / 退学 / 毕业：旧的“转出”并入退学，“休学”恢复为在读
            _conn.execute("UPDATE students SET enroll_status='withdrawn' WHERE enroll_status='transferred'")
            _conn.execute("UPDATE students SET enroll_status='active' WHERE enroll_status='suspended' OR enroll_status IS NULL OR enroll_status=''")
            ex_cols = {r["name"] for r in _conn.execute("PRAGMA table_info(exams)")}
            if "term_id" not in ex_cols:
                _conn.execute("ALTER TABLE exams ADD COLUMN term_id INTEGER")
            if "group_id" not in ex_cols:
                _conn.execute("ALTER TABLE exams ADD COLUMN group_id INTEGER")
            if "blind_review" not in ex_cols:
                _conn.execute("ALTER TABLE exams ADD COLUMN blind_review INTEGER DEFAULT 0")
            it_cols = {r["name"] for r in _conn.execute("PRAGMA table_info(items)")}
            if "reviewed_by" not in it_cols:
                _conn.execute("ALTER TABLE items ADD COLUMN reviewed_by INTEGER")
            if "reviewed_at" not in it_cols:
                _conn.execute("ALTER TABLE items ADD COLUMN reviewed_at REAL DEFAULT 0")
            # 为已有学校补齐默认当前学期，并把历史未绑定学期的考试归入默认学期
            yr = int(time.strftime("%Y"))
            mon = int(time.strftime("%m"))
            default_term_name = f"{yr}-{yr + 1}学年第一学期" if mon >= 8 else f"{yr - 1}-{yr}学年第二学期"
            for sch in _conn.execute("SELECT id FROM schools").fetchall():
                sid = sch["id"]
                trow = _conn.execute("SELECT id FROM terms WHERE school_id=? ORDER BY is_current DESC, id DESC LIMIT 1", (sid,)).fetchone()
                if not trow:
                    cur_t = _conn.execute(
                        "INSERT INTO terms (school_id, name, is_current, archived, created_at) VALUES (?, ?, 1, 0, ?)",
                        (sid, default_term_name, now()),
                    )
                    tid = cur_t.lastrowid
                else:
                    tid = trow["id"]
                _conn.execute("UPDATE exams SET term_id=? WHERE school_id=? AND term_id IS NULL", (tid, sid))
            from . import org   # v1.1 T1：学部与数字年级
            org.migrate(_conn)
            from . import subjects   # v1.1 T15：统一学科表
            subjects.migrate(_conn)
            from . import policy     # v1.1 T2：策略逐级继承
            policy.migrate(_conn)
            from . import people     # v1.1 T4 / T16：学生证件与各角色字段
            people.migrate(_conn)
            from . import snapshot   # v1.1 T8：答卷的班级快照
            snapshot.migrate(_conn)
            from . import candidates   # v1.1 T6：考号名单
            candidates.migrate(_conn)
            from . import assigned     # v1.1 T7：原始分与赋分
            assigned.migrate(_conn)
            from . import scoring      # v1.1 T9：AI 参考分 + 老师打分
            scoring.migrate(_conn)
            from . import multirule    # v1.1 T21 / T18：多选题少选规则、给分步长
            multirule.migrate(_conn)
            from . import gradework    # v1.1 T19 / T20：按份数分配、问题卷
            gradework.migrate(_conn)
            from . import governance   # v1.1 T12 / T14 / T17 / T22
            governance.migrate(_conn)
            from . import archive      # v1.1 T10：个人数据下载包
            archive.migrate(_conn)
            from . import backup       # v1.1 T11：备份记录
            backup.migrate(_conn)
            _migrate_p0_hardening(_conn)
        return _conn


def _migrate_p0_hardening(c: sqlite3.Connection) -> None:
    """P0 架构加固迁移：乐观锁版本、流水线代次、发布版本、幂等表与高频查询索引。"""
    it_cols = {r["name"] for r in c.execute("PRAGMA table_info(items)")}
    if "version" not in it_cols:
        c.execute("ALTER TABLE items ADD COLUMN version INTEGER NOT NULL DEFAULT 1")
    sub_cols = {r["name"] for r in c.execute("PRAGMA table_info(submissions)")}
    for col, ddl in (
        ("pipeline_gen", "INTEGER NOT NULL DEFAULT 1"),
        ("publish_version", "INTEGER NOT NULL DEFAULT 0"),
        ("published_at", "REAL DEFAULT 0"),
        ("published_by", "INTEGER"),
    ):
        if col not in sub_cols:
            c.execute(f"ALTER TABLE submissions ADD COLUMN {col} {ddl}")
    c.executescript("""
    CREATE TABLE IF NOT EXISTS idempotency_keys (
        scope TEXT NOT NULL, idem_key TEXT NOT NULL, user_id INTEGER NOT NULL,
        req_hash TEXT NOT NULL, status INTEGER NOT NULL DEFAULT 200,
        response TEXT NOT NULL DEFAULT '{}', created_at REAL NOT NULL,
        PRIMARY KEY (scope, idem_key, user_id));
    CREATE INDEX IF NOT EXISTS idx_idem_created ON idempotency_keys(created_at);
    CREATE INDEX IF NOT EXISTS idx_regions_exam ON regions(exam_id);
    CREATE INDEX IF NOT EXISTS idx_sub_status ON submissions(status);
    CREATE INDEX IF NOT EXISTS idx_sub_exam_status_pub ON submissions(exam_id, status, published);
    CREATE INDEX IF NOT EXISTS idx_sub_exam_student ON submissions(exam_id, student_id);
    CREATE INDEX IF NOT EXISTS idx_exams_group ON exams(group_id);
    CREATE INDEX IF NOT EXISTS idx_exams_term ON exams(term_id);
    CREATE INDEX IF NOT EXISTS idx_sessions_user ON sessions(user_id);
    CREATE INDEX IF NOT EXISTS idx_ga_sub ON grading_assignments(submission_id);
    CREATE INDEX IF NOT EXISTS idx_export_status ON export_jobs(status);
    CREATE INDEX IF NOT EXISTS idx_problem_item_status ON problem_items(item_id, status);
    CREATE INDEX IF NOT EXISTS idx_regrade_item_status ON regrade_requests(item_id, status);
    """)
    # 为历史库清理可能存在的重复 (submission_id, qno) 后再建唯一索引
    dups = c.execute(
        "SELECT submission_id, qno, MAX(id) AS keep_id FROM items GROUP BY submission_id, qno HAVING COUNT(*)>1"
    ).fetchall()
    for d in dups:
        c.execute("DELETE FROM items WHERE submission_id=? AND qno=? AND id!=?", (d["submission_id"], d["qno"], d["keep_id"]))
    c.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_items_sub_qno ON items(submission_id, qno)")


def _decode(row: sqlite3.Row | None) -> dict | None:
    if row is None:
        return None
    d = dict(row)
    for k in JSON_FIELDS & d.keys():
        try:
            d[k] = json.loads(d[k]) if isinstance(d[k], str) and d[k] else d[k]
        except json.JSONDecodeError:
            pass
    return d


def _encode(v: Any) -> Any:
    return json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else v


def q(sql: str, *args: Any) -> list[dict]:
    with _lock:
        return [_decode(r) for r in conn().execute(sql, [_encode(a) for a in args]).fetchall()]


def one(sql: str, *args: Any) -> dict | None:
    rows = q(sql, *args)
    return rows[0] if rows else None


def run(sql: str, *args: Any) -> int:
    with _lock:
        cur = conn().execute(sql, [_encode(a) for a in args])
        return cur.lastrowid


@contextmanager
def tx() -> Iterator[sqlite3.Connection]:
    with _lock:
        c = conn()
        if c.in_transaction:          # 嵌套调用：并入外层事务，由外层统一提交或回滚
            yield c
            return
        c.execute("BEGIN")
        try:
            yield c
            c.execute("COMMIT")
        except Exception:
            c.execute("ROLLBACK")
            raise


def insert(table: str, **fields: Any) -> int:
    keys = list(fields)
    return run(f"INSERT INTO {table} ({','.join(keys)}) VALUES ({','.join('?' * len(keys))})", *fields.values())


def update(table: str, where: str, where_args: tuple, **fields: Any) -> None:
    if not fields:
        return
    sets = ",".join(f"{k}=?" for k in fields)
    run(f"UPDATE {table} SET {sets} WHERE {where}", *fields.values(), *where_args)


def now() -> float:
    return time.time()
