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
  token_version INTEGER DEFAULT 0,                   -- 修改密码后递增，使旧令牌失效
  created_at REAL
);
CREATE TABLE IF NOT EXISTS classes (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  school_id INTEGER NOT NULL,
  name TEXT NOT NULL, grade TEXT DEFAULT '',
  invite_code TEXT UNIQUE NOT NULL,                  -- 学生、教师入班邀请码
  created_at REAL
);
CREATE TABLE IF NOT EXISTS class_teachers (
  class_id INTEGER, user_id INTEGER, subject TEXT DEFAULT '',
  PRIMARY KEY (class_id, user_id)
);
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
  created_at REAL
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
CREATE INDEX IF NOT EXISTS idx_audit_ts ON audit_logs(ts);
CREATE INDEX IF NOT EXISTS idx_items_sub ON items(submission_id);
CREATE INDEX IF NOT EXISTS idx_sub_exam ON submissions(exam_id);
CREATE INDEX IF NOT EXISTS idx_sub_student ON submissions(student_id);
CREATE INDEX IF NOT EXISTS idx_students_class ON students(class_id);
CREATE INDEX IF NOT EXISTS idx_exams_school ON exams(school_id);
"""

JSON_FIELDS = {"class_ids", "layout", "extra", "bbox", "rubric", "solution", "pages", "step_scores", "step_comments", "marks", "raw", "issues"}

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


def conn() -> sqlite3.Connection:
    global _conn
    with _lock:
        if _conn is None:
            settings.data_dir.mkdir(parents=True, exist_ok=True)
            _conn = sqlite3.connect(settings.data_dir / "hongbi.db", check_same_thread=False, isolation_level=None)
            _conn.row_factory = sqlite3.Row
            _conn.execute("PRAGMA journal_mode=WAL")
            _conn.executescript(SCHEMA)
        return _conn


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
