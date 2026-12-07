"""v1.1 T11：备份与恢复——本地路径、S3 兼容存储、WebDAV 三种存储各完成一次备份与恢复演练；增量、保留份数、加密、失败通知。"""
import os
import subprocess
import sys
import tempfile
import textwrap

from tests.test_roles import ROOT
from tests.test_v11_scoring import env  # noqa: F401

FAKES = textwrap.dedent('''
    import threading, http.server, urllib.parse
    from xml.sax.saxutils import escape
    STORE = {}
    class DAV(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a): pass
        def _p(self): return urllib.parse.unquote(urllib.parse.urlsplit(self.path).path)
        def do_PUT(self):
            n = int(self.headers.get("Content-Length") or 0); STORE[self._p()] = self.rfile.read(n); self.send_response(201); self.end_headers()
        def do_GET(self):
            p = self._p(); q = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
            if "list-type" in q:            # S3 ListObjectsV2
                bucket = p.strip("/"); pre = q.get("prefix", [""])[0]
                keys = sorted(k[len(bucket) + 2:] for k in STORE if k.startswith("/" + bucket + "/") and k[len(bucket) + 2:].startswith(pre))
                body = "<?xml version=\\"1.0\\"?><ListBucketResult xmlns=\\"http://s3.amazonaws.com/doc/2006-03-01/\\">" + "".join(
                    f"<Contents><Key>{escape(k)}</Key></Contents>" for k in keys) + "</ListBucketResult>"
                b = body.encode(); self.send_response(200); self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b); return
            if p not in STORE: self.send_response(404); self.end_headers(); return
            assert "Authorization" in self.headers
            b = STORE[p]; self.send_response(200); self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)
        def do_DELETE(self):
            STORE.pop(self._p(), None); self.send_response(204); self.end_headers()
        def do_MKCOL(self):
            self.send_response(201); self.end_headers()
        def do_PROPFIND(self):
            d = self._p()
            kids = sorted(k for k in STORE if k.startswith(d) and "/" not in k[len(d):])
            body = "<?xml version=\\"1.0\\"?><d:multistatus xmlns:d=\\"DAV:\\"><d:response><d:href>" + urllib.parse.quote(d) + "</d:href></d:response>" + "".join(
                f"<d:response><d:href>{urllib.parse.quote(k)}</d:href></d:response>" for k in kids) + "</d:multistatus>"
            b = body.encode(); self.send_response(207); self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), DAV)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    PORT = srv.server_address[1]
''')

DRILL = textwrap.dedent('''
    import json, time
    from PIL import Image
    from app import db, backup, sysconf
    db.conn()
    def write_file(name_color):
        p, rel = db.new_file("pages", "png"); Image.new("RGB", (40, 40), name_color).save(p); return rel, p.read_bytes()
    sch = db.insert("schools", name="备份校", teacher_code="BK0001", created_at=0)
    rel1, b1 = write_file("red")
    db.insert("settings", key="marker", value=json.dumps("v1"), updated_at=0)
    backup.save_settings({**TARGET, "enabled": True, "frequency": "daily", "keep": 2, "backup_password": "备份密码123"}, None)
    r1 = backup.run_backup("manual")
    assert r1["status"] == "done" and r1["files_total"] == 1 and r1["files_new"] == 1
    # 数据变化：新增一个文件、修改数据库
    rel2, b2 = write_file("blue")
    db.run("UPDATE settings SET value=? WHERE key='marker'", json.dumps("v2"))
    db.run("UPDATE schools SET name='改名了' WHERE id=?", sch)
    r2 = backup.run_backup("manual")
    assert r2["files_total"] == 2 and r2["files_new"] == 1          # 增量：只上传新图片
    snaps = backup.list_snapshots()
    assert [x["stamp"] for x in snaps] == [r2["stamp"], r1["stamp"]]
    # 恢复到第一次备份：数据库回到 v1；图片被删后会补回
    (db.settings.data_dir / rel1).unlink()
    res = backup.restore(r1["stamp"])
    assert res["pre_backup"] and res["files_written"] == 1
    assert json.loads(db.one("SELECT value FROM settings WHERE key='marker'")["value"]) == "v1"
    assert db.one("SELECT name FROM schools WHERE id=?", sch)["name"] == "备份校"
    assert (db.settings.data_dir / rel1).read_bytes() == b1
    # 保留 2 份：恢复时正在使用的快照不删；下一次备份后只剩最近 2 个，不再引用的图片对象被清理
    t = backup.make_target()
    manifests = lambda: [n for n in t.list("snapshots") if n.endswith(".manifest.enc")]
    assert len(manifests()) == 3
    (db.settings.data_dir / rel2).unlink(missing_ok=True)
    backup.run_backup("manual")
    assert len(manifests()) == 2 and len(t.list("objects")) == 2      # 恢复前的备份里还有蓝色图片
    backup.run_backup("manual")
    assert len(manifests()) == 2 and len(t.list("objects")) == 1      # 蓝色图片不再被引用，已清理
    # 加密：目标上看不到明文
    raw = t.get(next(n for n in t.list("snapshots") if n.endswith(".db.enc")))
    assert b"SQLite format" not in raw and "备份校".encode() not in raw
    # 密码错误不能读取
    bad = {**backup.settings(), "backup_password": "wrong"}
    try:
        backup.list_snapshots(bad); raise SystemExit("应拒绝")
    except ValueError as e:
        assert "密码" in str(e)
    print("OK")
''')


def _drill(target_setup: str, target_expr: str):
    data = tempfile.mkdtemp(prefix="hb_bk_")
    script = FAKES + target_setup + f"\nTARGET = {target_expr}\n" + DRILL
    r = subprocess.run([sys.executable, "-c", script], cwd=ROOT, env={**os.environ, "DATA_DIR": data}, capture_output=True, text=True, timeout=120)
    assert r.returncode == 0 and "OK" in r.stdout, r.stdout[-1500:] + r.stderr[-3000:]


def test_local_target():
    d = tempfile.mkdtemp(prefix="hb_bk_local_")
    _drill("", f'{{"target": "local", "local_path": {d!r}}}')


def test_s3_target():
    _drill("", '{"target": "s3", "s3_endpoint": f"http://127.0.0.1:{PORT}", "s3_bucket": "bk", "s3_access_key": "AK", "secret_key": "SK", "s3_prefix": "school1"}')


def test_webdav_target():
    _drill("", '{"target": "webdav", "webdav_url": f"http://127.0.0.1:{PORT}/dav", "webdav_user": "u", "password": "p"}')


def test_failure_notifies_and_local_path_guard():
    data = tempfile.mkdtemp(prefix="hb_bk_f_")
    script = textwrap.dedent(f'''
        from app import db, backup, auth
        db.conn(); auth.ensure_super_admin()
        try:
            backup.save_settings({{"target": "local", "local_path": {data!r} + "/inside", "backup_password": "x"}}, None)
            backup.run_backup("manual"); raise SystemExit("应拒绝")
        except ValueError as e:
            assert "数据目录" in str(e)
        backup.save_settings({{"target": "webdav", "webdav_url": "http://127.0.0.1:9/none"}}, None)
        try:
            backup.run_backup("scheduled"); raise SystemExit("应失败")
        except ValueError:
            pass
        assert db.one("SELECT status FROM backups ORDER BY id DESC")["status"] == "error"
        assert db.one("SELECT COUNT(*) AS n FROM notifications WHERE kind='backup_failed'")["n"] >= 1
        print("OK")
    ''')
    r = subprocess.run([sys.executable, "-c", script], cwd=ROOT, env={**os.environ, "DATA_DIR": data, "SUPER_ADMIN_LOGIN": "root", "SUPER_ADMIN_PASSWORD": "root123"},
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 0 and "OK" in r.stdout, r.stderr[-2500:]


def test_backup_api(env):  # noqa: F811
    from tests.test_roles import call
    from tests.test_v11_org import _school
    base, data = env
    S = call(base, "POST", "/api/auth/login", {"login": "root", "password": "root123"})[1]["token"]
    P = _school(base, S, "T11-单校", ["junior"], "63")
    bdir = tempfile.mkdtemp(prefix="hb_bk_api_")
    assert call(base, "PUT", "/api/platform/backup/settings", {"target": "local", "local_path": bdir, "backup_password": "pw-123456"}, P)[0] == 403
    assert call(base, "PUT", "/api/platform/backup/settings", {"target": "local", "local_path": bdir, "backup_password": "pw-123456", "keep": 5}, S)[0] == 200
    assert call(base, "POST", "/api/platform/backup/test", {}, S)[1]["ok"]
    st, r = call(base, "POST", "/api/backup/run", {}, P)                 # 单校部署：校长可以立即备份
    assert st == 200 and r["status"] == "done", r
    call(base, "POST", "/api/school/classes", {"name": "备份后新建班", "grade_no": 7}, P)
    snaps = call(base, "GET", "/api/backup/snapshots", None, P)[1]
    assert len(snaps) == 1
    assert call(base, "POST", "/api/backup/restore", {"stamp": snaps[0]["stamp"], "confirm": "好"}, P)[0] == 400
    st, r = call(base, "POST", "/api/backup/restore", {"stamp": snaps[0]["stamp"], "confirm": "确认恢复"}, P)
    assert st == 200 and r["pre_backup"], r
    names = [c["name"] for c in call(base, "GET", "/api/school/classes", None, P)[1]]
    assert "备份后新建班" not in names                                  # 恢复到备份时的状态
    hist = call(base, "GET", "/api/backup", None, S)[1]["history"]
    assert any(h["kind"] == "pre_restore" for h in hist)
    # 多校部署时校长不能操作
    _school(base, S, "T11-第二所", ["junior"], "63")
    assert call(base, "POST", "/api/backup/run", {}, P)[0] == 403
