"""备份与恢复（v1.1 T11）。

存储位置（BackupTarget）：本地路径、S3 兼容对象存储（阿里云 OSS、腾讯云 COS、MinIO 等）、WebDAV（坚果云、群晖、Nextcloud 等）。
每次备份：
- 数据库在线快照（SQLite backup API，不停机）+ 服务器密钥（解密证件号、模型密钥用），打包后加密上传为 snapshots/<时间>.db.enc；
- 图片增量：每个文件按内容摘要存为 objects/<sha256>.enc，目标上已有的不重复上传；
- 清单 snapshots/<时间>.manifest.enc 记录这次备份时每个文件对应的对象。
全部内容用“备份密码”派生的密钥加密（PBKDF2-SHA256 + Fernet）。盐和校验值存放在目标根目录 hongbi-backup.json，
换一台新服务器时，只要有备份密码就能恢复。保留份数之外的旧快照自动删除，不再被任何保留快照引用的图片对象一并清理。

恢复：校长和平台管理员发起；恢复前先自动备份一次当前数据（失败则不恢复）；写操作日志。
"""
from __future__ import annotations

import base64
import datetime as _dt
import hashlib
import hmac
import io
import json
import logging
import os
import re
import sqlite3
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path
from xml.etree import ElementTree

from . import db, sysconf
from .ai.providers.base import validate_outbound_url
from .config import ROOT as APP_ROOT

log = logging.getLogger("hongbi")
_run_lock = threading.Lock()
_STAMP_RE = re.compile(r"^[0-9]{8}-[0-9]{9}-[0-9a-f]{4}$")
_HASH_RE = re.compile(r"^[0-9a-f]{64}$")
_MAX_XML_BYTES = 16 * 1024 * 1024
_MAX_BLOB_BYTES = 512 * 1024 * 1024


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ValueError(f"备份目标返回了重定向（{code}），为防止 SSRF 已拒绝自动跳转")


_BACKUP_OPENER = urllib.request.build_opener(_NoRedirect())


def _allow_private_backup() -> bool:
    v = os.getenv("ALLOW_PRIVATE_BACKUP_URL", "1").strip().lower()
    return v not in ("0", "false", "no", "off")


def _validate_target_url(url: str) -> str:
    return validate_outbound_url(url, allow_private=_allow_private_backup(), resolve_dns=True)


def _read_limited(resp, limit: int) -> bytes:
    data = resp.read(limit + 1)
    if len(data) > limit:
        raise ValueError(f"备份目标响应过大（超过 {limit // (1024 * 1024)} MB）")
    return data


def _safe_xml(data: bytes) -> ElementTree.Element:
    if len(data) > _MAX_XML_BYTES:
        raise ValueError("备份目标返回的 XML 过大")
    head = data[:4096].upper()
    if b"<!DOCTYPE" in head or b"<!ENTITY" in head:
        raise ValueError("拒绝解析包含实体声明的 XML 响应")
    return ElementTree.fromstring(data)
SECRET_FIELDS = ("secret_key", "password", "backup_password")
DEFAULTS = {"enabled": False, "frequency": "daily", "hour": 2, "keep": 14, "target": "local",
            "local_path": "", "s3_endpoint": "", "s3_region": "us-east-1", "s3_bucket": "", "s3_access_key": "", "secret_key": "",
            "s3_prefix": "hongbi-backup", "webdav_url": "", "webdav_user": "", "password": "", "backup_password": ""}
FREQ = {"daily": 86400, "weekly": 7 * 86400, "hourly": 3600}


def migrate(conn) -> None:
    conn.executescript("""
    CREATE TABLE IF NOT EXISTS backups (
        id INTEGER PRIMARY KEY, kind TEXT, status TEXT, target TEXT, stamp TEXT, started_at REAL, finished_at REAL,
        db_size INTEGER DEFAULT 0, files_total INTEGER DEFAULT 0, files_new INTEGER DEFAULT 0, bytes_up INTEGER DEFAULT 0,
        error TEXT DEFAULT '', by_user INTEGER);
    """)


# ---------------------------------------------------------------- 设置
def settings(decrypted: bool = True) -> dict:
    s = {**DEFAULTS, **(sysconf.get("backup") or {})}
    if decrypted:
        for k in SECRET_FIELDS:
            s[k] = sysconf.decrypt(s.get(k) or "")
    return s


def public_settings() -> dict:
    s = settings()
    out = {k: v for k, v in s.items() if k not in SECRET_FIELDS}
    for k in SECRET_FIELDS:
        out["has_" + k] = bool(s.get(k))
    return out


def save_settings(b: dict, uid: int | None) -> dict:
    cur = settings(decrypted=False)
    for k, d in DEFAULTS.items():
        if k not in b:
            continue
        v = b[k]
        if k in SECRET_FIELDS:
            if v in (None, ""):          # 留空表示不修改
                continue
            cur[k] = sysconf.encrypt(str(v))
            continue
        if isinstance(d, bool):
            v = v in (True, 1, "1", "true", "on")
        elif isinstance(d, int):
            v = int(v)
        else:
            v = str(v).strip()
        cur[k] = v
    if cur["frequency"] not in FREQ:
        raise ValueError("备份频率只能是每小时、每天或每周")
    if not 0 <= int(cur["hour"]) <= 23:
        raise ValueError("备份时间请填 0～23 点")
    if not 1 <= int(cur["keep"]) <= 365:
        raise ValueError("保留份数请填 1～365")
    if cur["target"] not in ("local", "s3", "webdav"):
        raise ValueError("存储位置只能是本地路径、S3 兼容存储或 WebDAV")
    if cur.get("enabled") and not sysconf.decrypt(cur.get("backup_password") or ""):
        raise ValueError("开启备份前请设置备份密码（恢复时需要，请妥善保管）")
    sysconf.put("backup", cur, uid)
    return public_settings()


# ---------------------------------------------------------------- 存储位置
class BackupTarget:
    label = ""

    def put(self, name: str, data: bytes) -> None: raise NotImplementedError
    def get(self, name: str) -> bytes: raise NotImplementedError
    def delete(self, name: str) -> None: raise NotImplementedError
    def list(self, prefix: str) -> list[str]: raise NotImplementedError


class LocalTarget(BackupTarget):
    def __init__(self, path: str):
        if not path:
            raise ValueError("请填写本地备份路径")
        self.root = Path(path).expanduser().resolve()
        data_root = db.settings.data_dir.resolve()
        app_root = APP_ROOT.resolve()
        if self.root == data_root or data_root in self.root.parents:
            raise ValueError("本地备份路径不能放在数据目录里面（建议另一块硬盘或挂载的网络盘）")
        if self.root == app_root or app_root in self.root.parents:
            raise ValueError("本地备份路径不能放在程序目录里面（建议另一块硬盘或挂载的网络盘）")
        self.label = f"本地 {self.root}"

    def _p(self, name: str) -> Path:
        p = (self.root / name).resolve()
        if self.root not in p.parents:
            raise ValueError("非法路径")
        return p

    def put(self, name, data):
        p = self._p(name)
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(p.suffix + ".part")
        tmp.write_bytes(data)
        os.replace(tmp, p)

    def get(self, name):
        return self._p(name).read_bytes()

    def delete(self, name):
        self._p(name).unlink(missing_ok=True)

    def list(self, prefix):
        d = self._p(prefix + "/x").parent
        return sorted(f"{prefix}/{x.name}" for x in d.iterdir() if x.is_file() and not x.name.endswith(".part")) if d.is_dir() else []


class S3Target(BackupTarget):
    """S3 兼容对象存储（AWS Signature V4，路径风格）。"""

    def __init__(self, endpoint, region, bucket, access_key, secret_key, prefix=""):
        if not (endpoint and bucket and access_key and secret_key):
            raise ValueError("请填写 S3 的接口地址、存储桶、Access Key 和 Secret Key")
        self.endpoint = _validate_target_url(endpoint).rstrip("/")
        self.region, self.bucket, self.ak, self.sk = region or "us-east-1", bucket, access_key, secret_key
        self.prefix = prefix.strip("/")
        self.label = f"S3 {self.endpoint}/{bucket}/{self.prefix}"

    def _key(self, name):
        return f"{self.prefix}/{name}" if self.prefix else name

    def _req(self, method, key="", query=None, data=b""):
        u = urllib.parse.urlsplit(self.endpoint)
        path = "/" + self.bucket + ("/" + urllib.parse.quote(key, safe="/-_.~") if key else "")
        q = sorted((query or {}).items())
        qs = "&".join(f"{urllib.parse.quote(k, safe='-_.~')}={urllib.parse.quote(str(v), safe='-_.~')}" for k, v in q)
        now = _dt.datetime.now(_dt.timezone.utc)
        amz, day = now.strftime("%Y%m%dT%H%M%SZ"), now.strftime("%Y%m%d")
        ph = hashlib.sha256(data).hexdigest()
        headers = {"host": u.netloc, "x-amz-content-sha256": ph, "x-amz-date": amz}
        sh = ";".join(sorted(headers))
        creq = "\n".join([method, path, qs, "".join(f"{k}:{headers[k]}\n" for k in sorted(headers)), sh, ph])
        scope = f"{day}/{self.region}/s3/aws4_request"
        sts = "\n".join(["AWS4-HMAC-SHA256", amz, scope, hashlib.sha256(creq.encode()).hexdigest()])
        k = ("AWS4" + self.sk).encode()
        for part in (day, self.region, "s3", "aws4_request"):
            k = hmac.new(k, part.encode(), hashlib.sha256).digest()
        sig = hmac.new(k, sts.encode(), hashlib.sha256).hexdigest()
        headers["Authorization"] = f"AWS4-HMAC-SHA256 Credential={self.ak}/{scope}, SignedHeaders={sh}, Signature={sig}"
        _validate_target_url(self.endpoint)
        req = urllib.request.Request(f"{u.scheme}://{u.netloc}{path}" + (f"?{qs}" if qs else ""), data=data if method == "PUT" else None,
                                     method=method, headers={k_: v for k_, v in headers.items() if k_ != "host"})
        with _BACKUP_OPENER.open(req, timeout=120) as r:
            return _read_limited(r, _MAX_BLOB_BYTES)

    def put(self, name, data):
        self._req("PUT", self._key(name), data=data)

    def get(self, name):
        return self._req("GET", self._key(name))

    def delete(self, name):
        self._req("DELETE", self._key(name))

    def list(self, prefix):
        out, token = [], None
        while True:
            q = {"list-type": "2", "prefix": self._key(prefix) + "/"}
            if token:
                q["continuation-token"] = token
            root = _safe_xml(self._req("GET", query=q))
            ns = root.tag.split("}")[0] + "}" if root.tag.startswith("{") else ""
            for c in root.iter(f"{ns}Contents"):
                key = c.find(f"{ns}Key").text
                out.append(key[len(self.prefix) + 1:] if self.prefix else key)
            t = root.find(f"{ns}NextContinuationToken")
            if t is None or not t.text:
                return sorted(out)
            token = t.text


class WebDAVTarget(BackupTarget):
    def __init__(self, url, user, password):
        if not url:
            raise ValueError("请填写 WebDAV 地址")
        self.base = _validate_target_url(url).rstrip("/") + "/"
        auth = base64.b64encode(f"{user}:{password}".encode()).decode()
        self.headers = {"Authorization": "Basic " + auth}
        self.label = f"WebDAV {self.base}"
        self._dirs: set[str] = set()

    def _req(self, method, name="", data=None, headers=None):
        _validate_target_url(self.base)
        req = urllib.request.Request(self.base + urllib.parse.quote(name), data=data, method=method, headers={**self.headers, **(headers or {})})
        with _BACKUP_OPENER.open(req, timeout=120) as r:
            return _read_limited(r, _MAX_BLOB_BYTES)

    def _mkdirs(self, name):
        parts = name.split("/")[:-1]
        for i in range(1, len(parts) + 1):
            d = "/".join(parts[:i]) + "/"
            if d in self._dirs:
                continue
            try:
                self._req("MKCOL", d)
            except urllib.error.HTTPError as e:
                if e.code not in (405, 301, 409):      # 405：目录已存在
                    raise
            self._dirs.add(d)

    def put(self, name, data):
        self._mkdirs(name)
        self._req("PUT", name, data=data)

    def get(self, name):
        return self._req("GET", name)

    def delete(self, name):
        try:
            self._req("DELETE", name)
        except urllib.error.HTTPError as e:
            if e.code != 404:
                raise

    def list(self, prefix):
        try:
            body = self._req("PROPFIND", prefix + "/", headers={"Depth": "1"})
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return []
            raise
        root = _safe_xml(body)
        out = []
        for h in root.iter("{DAV:}href"):
            path = urllib.parse.unquote(urllib.parse.urlsplit(h.text or "").path)
            nm = path.rstrip("/").split("/")[-1]
            if nm and not path.endswith("/") and nm != prefix:
                out.append(f"{prefix}/{nm}")
        return sorted(out)


def make_target(s: dict | None = None) -> BackupTarget:
    s = s or settings()
    if s["target"] == "local":
        return LocalTarget(s["local_path"])
    if s["target"] == "s3":
        return S3Target(s["s3_endpoint"], s["s3_region"], s["s3_bucket"], s["s3_access_key"], s["secret_key"], s["s3_prefix"])
    return WebDAVTarget(s["webdav_url"], s["webdav_user"], s["password"])


# ---------------------------------------------------------------- 加密
def _fernet(password: str, salt: bytes):
    from cryptography.fernet import Fernet
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
    key = PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=salt, iterations=200_000).derive(password.encode())
    return Fernet(base64.urlsafe_b64encode(key))


def _cipher_for(target: BackupTarget, password: str, create: bool):
    """读取（或首次创建）目标上的 hongbi-backup.json，校验备份密码。"""
    if not password:
        raise ValueError("没有设置备份密码")
    try:
        meta = json.loads(target.get("hongbi-backup.json"))
    except Exception:  # noqa: BLE001
        meta = None
    if meta is None:
        if not create:
            raise ValueError("这个存储位置上没有红笔阅卷的备份")
        salt = os.urandom(16)
        f = _fernet(password, salt)
        meta = {"version": 1, "salt": base64.b64encode(salt).decode(), "check": f.encrypt(b"hongbi").decode(), "created_at": time.time()}
        target.put("hongbi-backup.json", json.dumps(meta).encode())
        return f
    f = _fernet(password, base64.b64decode(meta["salt"]))
    try:
        f.decrypt(meta["check"].encode())
    except Exception as e:  # noqa: BLE001
        raise ValueError("备份密码与这个存储位置上已有的备份不一致") from e
    return f


# ---------------------------------------------------------------- 备份
def _db_snapshot() -> bytes:
    fd, tmp = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    try:
        dst = sqlite3.connect(tmp)
        with db._lock:
            db.conn().backup(dst)
        dst.close()
        return Path(tmp).read_bytes()
    finally:
        os.unlink(tmp)


def _secret_key_text() -> str:
    raw = os.getenv("SECRET_KEY", "").strip()
    if raw:
        return ""                                        # 使用环境变量的部署：密钥由部署方自行保管
    p = db.settings.data_dir / "secret.key"
    return p.read_text().strip() if p.exists() else ""


def _local_files() -> dict[str, Path]:
    root = db.settings.data_dir / "files"
    out = {}
    if root.is_dir():
        for p in root.rglob("*"):
            if p.is_file() and not p.name.endswith(".part"):
                out["files/" + p.relative_to(root).as_posix()] = p
    return out


def run_backup(kind: str = "manual", by: int | None = None, s: dict | None = None, protect: set[str] | None = None) -> dict:
    s = s or settings()
    if not _run_lock.acquire(blocking=False):
        raise ValueError("已有备份或恢复正在进行，请稍后再试")
    bid = db.insert("backups", kind=kind, status="running", started_at=db.now(), by_user=by)
    try:
        target = make_target(s)
        f = _cipher_for(target, s["backup_password"], create=True)
        now_ = time.time()     # 时间精确到毫秒（按名字排序即按时间），加随机后缀避免重名
        stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(now_)) + f"{int(now_ * 1000) % 1000:03d}-" + os.urandom(2).hex()
        existing = {n.split("/")[-1][:-4] for n in target.list("objects")}
        manifest, new, up = {}, 0, 0
        for rel, p in _local_files().items():
            data = p.read_bytes()
            h = hashlib.sha256(data).hexdigest()
            manifest[rel] = h
            if h not in existing:
                enc = f.encrypt(data)
                target.put(f"objects/{h}.enc", enc)
                existing.add(h)
                new += 1
                up += len(enc)
        snap = _db_snapshot()
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("hongbi.db", snap)
            z.writestr("secret.key", _secret_key_text())
        enc = f.encrypt(buf.getvalue())
        target.put(f"snapshots/{stamp}.db.enc", enc)
        up += len(enc)
        info = {"stamp": stamp, "created_at": time.time(), "kind": kind, "files": manifest, "db_size": len(snap)}
        target.put(f"snapshots/{stamp}.manifest.enc", f.encrypt(json.dumps(info).encode()))
        _prune(target, f, int(s["keep"]), protect or set())
        db.update("backups", "id=?", (bid,), status="done", stamp=stamp, target=target.label, finished_at=db.now(),
                  db_size=len(snap), files_total=len(manifest), files_new=new, bytes_up=up)
        return db.one("SELECT * FROM backups WHERE id=?", bid)
    except Exception as e:  # noqa: BLE001
        log.exception("备份失败")
        db.update("backups", "id=?", (bid,), status="error", error=str(e)[:500], finished_at=db.now())
        _notify_failure(str(e))
        raise ValueError(f"备份失败：{e}") from e
    finally:
        _run_lock.release()


def _prune(target: BackupTarget, f, keep: int, protect: set[str]) -> None:
    """只保留最近 keep 份；protect 里的快照（正在恢复的）不删除。"""
    stamps = sorted({n.split("/")[-1].split(".")[0] for n in target.list("snapshots") if n.endswith(".manifest.enc")})
    old = [x for x in (stamps[:-keep] if len(stamps) > keep else []) if x not in protect]
    for st in old:
        target.delete(f"snapshots/{st}.db.enc")
        target.delete(f"snapshots/{st}.manifest.enc")
    if not old:
        return
    used = set()
    for st in [x for x in stamps if x not in old]:
        used |= set(json.loads(f.decrypt(target.get(f"snapshots/{st}.manifest.enc")))["files"].values())
    for n in target.list("objects"):
        if n.split("/")[-1][:-4] not in used:
            target.delete(n)


def _notify_failure(msg: str) -> None:
    try:
        from . import campus
        uids = [r["id"] for r in db.q("SELECT id FROM users WHERE role='super' AND status='active'")]
        campus.notify(uids, "backup_failed", "备份失败", msg[:300], "#/system")
        sysconf.audit({}, "backup_failed", "", msg[:300], ok=False)
    except Exception:  # noqa: BLE001
        pass


def run_due() -> dict | None:
    s = settings()
    if not s["enabled"] or not s["backup_password"]:
        return None
    last = db.one("SELECT MAX(started_at) AS t FROM backups WHERE kind='scheduled' AND status IN ('done','running')")["t"] or 0
    period = FREQ.get(s["frequency"], 86400)
    if time.time() - last < period - 600:
        return None
    if s["frequency"] != "hourly" and time.localtime().tm_hour < int(s["hour"]) and time.time() - last < period * 2:
        return None
    try:
        return run_backup("scheduled", None, s)
    except ValueError as e:
        return {"error": str(e)}


# ---------------------------------------------------------------- 恢复
def list_snapshots(s: dict | None = None) -> list[dict]:
    s = s or settings()
    target = make_target(s)
    f = _cipher_for(target, s["backup_password"], create=False)
    out = []
    for n in target.list("snapshots"):
        if n.endswith(".manifest.enc"):
            info = json.loads(f.decrypt(target.get(n)))
            out.append({"stamp": info["stamp"], "created_at": info["created_at"], "kind": info.get("kind", ""),
                        "files": len(info["files"]), "db_size": info.get("db_size", 0)})
    return sorted(out, key=lambda x: x["created_at"], reverse=True)


def restore(stamp: str, by: int | None = None, s: dict | None = None) -> dict:
    """恢复到某个快照：先自动备份当前数据，再替换数据库并补齐图片。"""
    stamp = str(stamp or "").strip()
    if not _STAMP_RE.fullmatch(stamp):
        raise ValueError("无效的备份快照编号")
    s = s or settings()
    target = make_target(s)
    f = _cipher_for(target, s["backup_password"], create=False)
    info = json.loads(f.decrypt(target.get(f"snapshots/{stamp}.manifest.enc")))
    pre = run_backup("pre_restore", by, s, protect={stamp})   # 失败会抛出，不再继续恢复
    if not _run_lock.acquire(blocking=False):
        raise ValueError("已有备份或恢复正在进行，请稍后再试")
    try:
        z = zipfile.ZipFile(io.BytesIO(f.decrypt(target.get(f"snapshots/{stamp}.db.enc"))))
        restored, wrote = 0, 0
        root = db.settings.data_dir
        files_root = (root / "files").resolve()
        for rel, h in info["files"].items():
            if not _HASH_RE.fullmatch(str(h or "")):
                raise ValueError("备份清单包含非法的对象摘要")
            p = (root / rel).resolve()
            if files_root not in p.parents:
                continue
            if p.is_file() and hashlib.sha256(p.read_bytes()).hexdigest() == h:
                continue
            dec = f.decrypt(target.get(f"objects/{h}.enc"))
            if hashlib.sha256(dec).hexdigest() != h:
                raise ValueError(f"备份对象完整性校验失败：{h[:12]}")
            p.parent.mkdir(parents=True, exist_ok=True)
            part = p.with_suffix(p.suffix + ".part")
            part.write_bytes(dec)
            os.replace(part, p)
            wrote += 1
        key = z.read("secret.key").decode().strip()
        key_note = ""
        fd, tmp = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        try:
            Path(tmp).write_bytes(z.read("hongbi.db"))
            src = sqlite3.connect(tmp)
            try:
                with db._lock:
                    src.backup(db.conn())
                    restored = 1
                    if key and key != _secret_key_text():
                        if os.getenv("SECRET_KEY", "").strip():
                            key_note = "备份时的服务器密钥与当前环境变量 SECRET_KEY 不一致，证件号和模型密钥可能无法解密"
                        else:
                            sysconf._write_secret_file(root / "secret.key", key)
                            sysconf.reset_cipher()
                    sysconf.clear_cache()
                    db._conn.close()
                    db._conn = None
                    db.conn()
            finally:
                src.close()
        finally:
            os.unlink(tmp)
        from .ai import gateway as gw
        gw.reload()
        return {"stamp": stamp, "files_written": wrote, "db": restored, "pre_backup": pre["stamp"], "note": key_note}
    finally:
        _run_lock.release()
