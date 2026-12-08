# -*- coding: utf-8 -*-
"""钉钉免登 / 扫码登录 + 人员绑定 + 发布目录外的持久化。

设计要点（对齐「质量工作台」的做法，但保持这个复刻版的最小依赖）：
1. 凭据只放服务端 dingtalk.json（或环境变量），前端只拿得到 corpid。
2. 钉钉 userid 是人员绑定的唯一键：首次登录自动建号，之后按 userid 认人。
3. 数据（用户 / 会话 / 识别任务 / 上传图）放在发布目录之外，
   重新发布会整包替换项目目录，但不会碰到这里的数据。
4. 只用 Python 标准库，线上除 Pillow 外不需要额外依赖。
"""
import json
import os
import sqlite3
import threading
import time
import traceback
import urllib.parse
import urllib.request
import uuid

BASE = os.path.dirname(os.path.abspath(__file__))
CONFIG_FILE = os.path.join(BASE, "dingtalk.json")

# 发布目录外：本机与托管沙箱用同一套逻辑，换沙箱前的同一实例数据不丢。
DATA_DIR = os.environ.get("DB_DATA_DIR", "").strip() or os.path.join(
    os.path.expanduser("~"), "drawing-bubble-data")
DB_PATH = os.path.join(DATA_DIR, "app.db")
UPLOAD_DIR = os.path.join(DATA_DIR, "uploads")

SESSION_TTL = 180 * 24 * 3600
_LOCK = threading.RLock()
_TOKEN = {"value": "", "exp": 0.0, "key": ""}
# OAuth state 改存 SQLite：托管沙箱可能多实例或重启，放内存会偶发「登录态已过期」。
_STATE_TTL = 900


# ---------------------------------------------------------------- 配置

def config():
    """读 dingtalk.json；环境变量优先，方便不在发布包里放密钥。"""
    try:
        with open(CONFIG_FILE, "r", encoding="utf-8") as fh:
            j = json.load(fh)
        if not isinstance(j, dict):
            j = {}
    except Exception:
        j = {}
    c = {
        "corpid": os.environ.get("DB_DT_CORPID", "").strip() or str(j.get("corpid") or "").strip(),
        "agentid": os.environ.get("DB_DT_AGENTID", "").strip() or str(j.get("agentid") or "").strip(),
        "appkey": os.environ.get("DB_DT_APPKEY", "").strip() or str(j.get("appkey") or "").strip(),
        "appsecret": os.environ.get("DB_DT_APPSECRET", "").strip() or str(j.get("appsecret") or "").strip(),
        "public_url": os.environ.get("DB_PUBLIC_URL", "").strip() or str(j.get("public_url") or "").strip(),
        "auto_provision": j.get("auto_provision", True) is not False,
        "default_role": str(j.get("default_role") or "member"),
        "admin_userids": [str(x).strip() for x in (j.get("admin_userids") or []) if str(x).strip()],
        # 没有任何管理员时，把最早登录的那个人提升为管理员，避免管理页死锁。
        "bootstrap_admin": j.get("bootstrap_admin", True) is not False,
    }
    return c


def secret_path():
    return os.path.join(DATA_DIR, "secret.json")


def read_secret():
    """运行时填入的第三方密钥，落在发布目录之外，重新发布不会丢也不会进发布包。"""
    try:
        with open(secret_path(), "r", encoding="utf-8") as fh:
            return str((json.load(fh) or {}).get("deepseek_api_key") or "").strip()
    except Exception:
        return ""


def write_secret(key):
    os.makedirs(DATA_DIR, exist_ok=True)
    with open(secret_path(), "w", encoding="utf-8") as fh:
        json.dump({"deepseek_api_key": str(key).strip()}, fh)
    return True


def ready():
    c = config()
    return bool(c["corpid"] and c["agentid"] and c["appkey"] and c["appsecret"])


def login_mode():
    return "dingtalk" if ready() else "demo"


# ---------------------------------------------------------------- 钉钉接口

def _http(url, payload=None, headers=None, timeout=10):
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    hdr = {"Content-Type": "application/json"}
    if headers:
        hdr.update(headers)
    req = urllib.request.Request(url, data=data, headers=hdr,
                                 method="POST" if data is not None else "GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", "replace")
    except Exception as exc:
        # 钉钉用 HTTP 403/400 返回具体原因；不读 body 就只剩一句干巴巴的
        # "HTTP Error 403: Forbidden"，没法判断是权限没开还是参数不对。
        body = ""
        http_err = getattr(exc, "read", None)
        if callable(http_err):
            try:
                body = exc.read().decode("utf-8", "replace")
            except Exception:
                body = ""
        try:
            j = json.loads(body) if body else {}
        except Exception:
            j = {}
        detail = (j.get("message") or j.get("sub_msg") or j.get("errmsg")
                  or j.get("code") or body[:200] or str(exc))
        code = getattr(exc, "code", "")
        if str(code) == "403":
            scopes = (j.get("accessdenieddetail") or {}).get("requiredScopes") or []
            if scopes:
                detail += "；请在开发者后台「开发配置 → 权限管理」申请权限点 %s，并重新发布应用版本" % "、".join(scopes)
            else:
                detail += "；请检查应用的接口权限，并重新发布应用版本"
        raise RuntimeError("钉钉接口 %s：%s" % (code, detail))
    return json.loads(raw) if raw else {}


def token():
    """企业内部应用 access_token，缓存到过期前 60 秒。"""
    c = config()
    with _LOCK:
        if _TOKEN["value"] and _TOKEN["key"] == c["appkey"] and time.time() < _TOKEN["exp"] - 60:
            return _TOKEN["value"]
    url = ("https://oapi.dingtalk.com/gettoken?appkey=" + urllib.parse.quote(c["appkey"]) +
           "&appsecret=" + urllib.parse.quote(c["appsecret"]))
    r = _http(url)
    if r.get("errcode") != 0:
        raise RuntimeError("取钉钉 token 失败：%s %s" % (r.get("errcode"), r.get("errmsg")))
    with _LOCK:
        _TOKEN.update({"value": r["access_token"],
                       "exp": time.time() + int(r.get("expires_in") or 7200),
                       "key": c["appkey"]})
    return r["access_token"]


def user_profile(userid):
    """拉钉钉通讯录里的姓名 / 职位 / 部门，用于自动建号时落档。"""
    try:
        r = _http("https://oapi.dingtalk.com/topapi/v2/user/get?access_token="
                  + urllib.parse.quote(token()), {"userid": userid, "language": "zh_CN"})
        if r.get("errcode") != 0:
            return {}
        res = r.get("result") or {}
        return {"name": str(res.get("name") or "").strip(),
                "title": str(res.get("title") or "").strip(),
                "dept_ids": [str(x) for x in (res.get("dept_id_list") or [])]}
    except Exception:
        return {}


def user_by_code(code):
    """端内免登：JSAPI 的 authCode 换 userid。"""
    if not code:
        raise ValueError("缺钉钉免登 code")
    r = _http("https://oapi.dingtalk.com/topapi/v2/user/getuserinfo?access_token="
              + urllib.parse.quote(token()), {"code": code})
    if r.get("errcode") != 0:
        raise RuntimeError("钉钉免登失败：%s %s" % (r.get("errcode"), r.get("errmsg")))
    res = r.get("result") or {}
    userid = str(res.get("userid") or "").strip()
    if not userid:
        raise RuntimeError("钉钉没有返回 userid")
    return {"userid": userid, "name": str(res.get("name") or "").strip()}


def oauth_authorize_url(redirect_uri, state):
    c = config()
    q = {"redirect_uri": redirect_uri, "response_type": "code", "client_id": c["appkey"],
         "scope": "openid", "state": state, "prompt": "consent"}
    return "https://login.dingtalk.com/oauth2/auth?" + urllib.parse.urlencode(q)


def user_by_oauth_code(code):
    """端外扫码：授权码 → unionId → 本企业 userid。"""
    c = config()
    tok = _http("https://api.dingtalk.com/v1.0/oauth2/userAccessToken",
                {"clientId": c["appkey"], "clientSecret": c["appsecret"],
                 "code": code, "grantType": "authorization_code"})
    at = (tok or {}).get("accessToken")
    if not at:
        raise RuntimeError((tok or {}).get("message") or "换取登录令牌失败")
    me = _http("https://api.dingtalk.com/v1.0/contact/users/me",
               headers={"x-acs-dingtalk-access-token": at})
    unionid = str(me.get("unionId") or "").strip()
    nick = str(me.get("nick") or "").strip()
    if not unionid:
        raise RuntimeError("钉钉没有返回 unionId")
    r = _http("https://oapi.dingtalk.com/topapi/user/getbyunionid?access_token="
              + urllib.parse.quote(token()), {"unionid": unionid})
    userid = str((r.get("result") or {}).get("userid") or "").strip()
    if not userid:
        # errcode=88 / sub_code=60011 通常是缺 qyapi_get_member 权限，
        # 原先把这种「权限没开」误报成「不在通讯录里」，会带偏排查方向。
        detail = r.get("sub_msg") or r.get("errmsg") or "未找到"
        raise RuntimeError("按 unionId 查不到本企业 userid：%s" % detail)
    return {"userid": userid, "name": nick}


def new_state(query_string):
    _purge_states()
    state = uuid.uuid4().hex
    with _LOCK:
        conn = _conn()
        try:
            conn.execute("INSERT INTO oauth_states(state,exp,qs) VALUES(?,?,?)",
                         (state, time.time() + _STATE_TTL, query_string or ""))
            conn.commit()
        finally:
            conn.close()
    return state


def take_state(state):
    _purge_states()
    with _LOCK:
        conn = _conn()
        try:
            row = conn.execute("SELECT exp,qs FROM oauth_states WHERE state=?",
                               (state or "",)).fetchone()
            conn.execute("DELETE FROM oauth_states WHERE state=?", (state or "",))
            conn.commit()
        finally:
            conn.close()
    if not row or row["exp"] < time.time():
        raise RuntimeError("登录态已过期，请重新点「用钉钉登录」")
    return row["qs"]


def _purge_states():
    with _LOCK:
        conn = _conn()
        try:
            conn.execute("DELETE FROM oauth_states WHERE exp < ?", (time.time(),))
            conn.commit()
        finally:
            conn.close()


# ---------------------------------------------------------------- 存储

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  role TEXT NOT NULL DEFAULT 'member',
  dingtalk_userid TEXT UNIQUE,
  dept TEXT DEFAULT '',
  title TEXT DEFAULT '',
  active INTEGER NOT NULL DEFAULT 1,
  created_at TEXT,
  last_login TEXT
);
CREATE TABLE IF NOT EXISTS sessions (
  sid TEXT PRIMARY KEY,
  user_id TEXT NOT NULL,
  created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS jobs (
  job_id TEXT PRIMARY KEY,
  user_id TEXT DEFAULT '',
  filename TEXT DEFAULT '',
  payload TEXT NOT NULL,
  created_at TEXT,
  updated_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_jobs_user ON jobs(user_id, created_at DESC);
CREATE TABLE IF NOT EXISTS oauth_states (
  state TEXT PRIMARY KEY,
  exp REAL NOT NULL,
  qs TEXT DEFAULT ''
);
"""


def init_storage():
    global DATA_DIR, DB_PATH, UPLOAD_DIR
    try:
        os.makedirs(DATA_DIR, exist_ok=True)
        os.makedirs(UPLOAD_DIR, exist_ok=True)
    except OSError:
        # 极少数只读 HOME 的环境：退回项目内的 data/，仍能用，只是发布会覆盖。
        DATA_DIR = os.path.join(BASE, "data")
        DB_PATH = os.path.join(DATA_DIR, "app.db")
        UPLOAD_DIR = os.path.join(DATA_DIR, "uploads")
        os.makedirs(DATA_DIR, exist_ok=True)
        os.makedirs(UPLOAD_DIR, exist_ok=True)
    with _LOCK:
        conn = sqlite3.connect(DB_PATH, timeout=15)
        try:
            conn.executescript(SCHEMA)
            conn.commit()
        finally:
            conn.close()
    return DATA_DIR


def _conn():
    conn = sqlite3.connect(DB_PATH, timeout=15)
    conn.row_factory = sqlite3.Row
    return conn


def _now():
    return time.strftime("%Y-%m-%d %H:%M:%S")


def identify(userid, nick=""):
    """人员绑定：按钉钉 userid 认人；首次登录按策略自动建号。"""
    c = config()
    with _LOCK:
        conn = _conn()
        try:
            row = conn.execute("SELECT * FROM users WHERE dingtalk_userid=?", (userid,)).fetchone()
            if row:
                if not row["active"]:
                    raise PermissionError("这个账号已被停用，请联系管理员")
                conn.execute("UPDATE users SET last_login=? WHERE id=?", (_now(), row["id"]))
                conn.commit()
                return dict(row)
            if not c["auto_provision"]:
                raise PermissionError("你这个钉钉账号还没开通，请联系管理员在人员里绑定 userid")
            prof = user_profile(userid)
            name = prof.get("name") or nick or ("钉钉用户" + userid[-4:])
            uid = "dt_" + "".join(ch for ch in userid if ch.isalnum())[-12:]
            if conn.execute("SELECT 1 FROM users WHERE id=?", (uid,)).fetchone():
                uid = "u-" + uuid.uuid4().hex[:10]
            role = "admin" if userid in c["admin_userids"] else c["default_role"]
            conn.execute(
                "INSERT INTO users(id,name,role,dingtalk_userid,dept,title,active,created_at,last_login) "
                "VALUES(?,?,?,?,?,?,1,?,?)",
                (uid, name, role, userid, "", prof.get("title") or "", _now(), _now()))
            conn.commit()
            return dict(conn.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone())
        finally:
            conn.close()


def create_session(user_id):
    sid = uuid.uuid4().hex + uuid.uuid4().hex[:8]
    with _LOCK:
        conn = _conn()
        try:
            conn.execute("DELETE FROM sessions WHERE created_at < ?", (time.time() - SESSION_TTL,))
            conn.execute("INSERT INTO sessions(sid,user_id,created_at) VALUES(?,?,?)",
                         (sid, user_id, time.time()))
            conn.commit()
        finally:
            conn.close()
    return sid


def session_user(sid):
    if not sid:
        return None
    with _LOCK:
        conn = _conn()
        try:
            row = conn.execute(
                "SELECT u.* FROM sessions s JOIN users u ON u.id=s.user_id "
                "WHERE s.sid=? AND s.created_at>? AND u.active=1",
                (sid, time.time() - SESSION_TTL)).fetchone()
            if not row:
                return None
            d = dict(row)
            c = config()
            if c.get("bootstrap_admin") and d.get("role") != "admin":
                n = conn.execute("SELECT COUNT(*) FROM users WHERE active=1 AND role='admin'").fetchone()[0]
                if n == 0:
                    first = conn.execute(
                        "SELECT id FROM users WHERE active=1 ORDER BY created_at ASC, rowid ASC LIMIT 1"
                    ).fetchone()
                    if first and first["id"] == d["id"]:
                        conn.execute("UPDATE users SET role='admin' WHERE id=?", (d["id"],))
                        conn.commit()
                        d["role"] = "admin"
            return d
        finally:
            conn.close()


def drop_session(sid):
    if not sid:
        return
    with _LOCK:
        conn = _conn()
        try:
            conn.execute("DELETE FROM sessions WHERE sid=?", (sid,))
            conn.commit()
        finally:
            conn.close()


def list_users():
    with _LOCK:
        conn = _conn()
        try:
            return [dict(r) for r in conn.execute("SELECT * FROM users ORDER BY created_at DESC")]
        finally:
            conn.close()


def set_user(userid, name="", role="", active=None):
    """管理员手工绑定 / 改角色 / 停用。userid 为钉钉 userid。"""
    with _LOCK:
        conn = _conn()
        try:
            row = conn.execute("SELECT * FROM users WHERE dingtalk_userid=?", (userid,)).fetchone()
            if row:
                conn.execute("UPDATE users SET name=?, role=?, active=? WHERE dingtalk_userid=?",
                             (name or row["name"], role or row["role"],
                              row["active"] if active is None else int(bool(active)), userid))
            else:
                conn.execute(
                    "INSERT INTO users(id,name,role,dingtalk_userid,dept,title,active,created_at,last_login) "
                    "VALUES(?,?,?,?,?,?,?,?,?)",
                    ("dt_" + "".join(ch for ch in userid if ch.isalnum())[-12:],
                     name or userid, role or "member", userid, "", "",
                     1 if active is None else int(bool(active)), _now(), ""))
            conn.commit()
            return dict(conn.execute("SELECT * FROM users WHERE dingtalk_userid=?", (userid,)).fetchone())
        finally:
            conn.close()


class JobStore:
    """把原来的内存 JOBS 字典换成 SQLite，调用方代码几乎不用改。"""

    def _get(self, job_id):
        with _LOCK:
            conn = _conn()
            try:
                row = conn.execute("SELECT payload FROM jobs WHERE job_id=?", (job_id,)).fetchone()
                return json.loads(row["payload"]) if row else None
            finally:
                conn.close()

    def owner(self, job_id):
        """任务归属，用于钉钉模式下的按人隔离。DB 里没有的任务（示例图纸）返回 None。"""
        with _LOCK:
            conn = _conn()
            try:
                row = conn.execute("SELECT user_id FROM jobs WHERE job_id=?", (job_id,)).fetchone()
                return row["user_id"] if row else None
            finally:
                conn.close()

    def __contains__(self, job_id):
        return self._get(job_id) is not None

    def __getitem__(self, job_id):
        v = self._get(job_id)
        if v is None:
            raise KeyError(job_id)
        return v

    def get(self, job_id, default=None):
        v = self._get(job_id)
        return default if v is None else v

    def __setitem__(self, job_id, value):
        self.save(job_id, value)

    def save(self, job_id, value, user_id="", filename=""):
        with _LOCK:
            conn = _conn()
            try:
                old = conn.execute("SELECT user_id,filename,created_at FROM jobs WHERE job_id=?",
                                   (job_id,)).fetchone()
                uid = user_id or (old["user_id"] if old else "")
                fn = filename or (old["filename"] if old else "") or str(value.get("original_filename") or "")
                now = _now()
                conn.execute(
                    "INSERT INTO jobs(job_id,user_id,filename,payload,created_at,updated_at) "
                    "VALUES(?,?,?,?,?,?) ON CONFLICT(job_id) DO UPDATE SET "
                    "user_id=excluded.user_id,filename=excluded.filename,payload=excluded.payload,"
                    "updated_at=excluded.updated_at",
                    (job_id, uid, fn, json.dumps(value, ensure_ascii=False),
                     old["created_at"] if old else now, now))
                conn.commit()
            finally:
                conn.close()

    def pop(self, job_id, default=None):
        v = self._get(job_id)
        if v is None:
            return default
        self.delete(job_id)
        return v

    def delete(self, job_id):
        with _LOCK:
            conn = _conn()
            try:
                conn.execute("DELETE FROM jobs WHERE job_id=?", (job_id,))
                conn.commit()
            finally:
                conn.close()
        try:
            os.remove(os.path.join(UPLOAD_DIR, job_id + ".png"))
        except OSError:
            pass

    def list(self, user_id=None, limit=50):
        with _LOCK:
            conn = _conn()
            try:
                if user_id is None:
                    rows = conn.execute("SELECT * FROM jobs ORDER BY created_at DESC LIMIT ?", (limit,))
                else:
                    rows = conn.execute("SELECT * FROM jobs WHERE user_id=? "
                                        "ORDER BY created_at DESC LIMIT ?", (user_id, limit))
                out = []
                for r in rows:
                    try:
                        p = json.loads(r["payload"])
                    except Exception:
                        p = {}
                    out.append({"job_id": r["job_id"], "filename": r["filename"],
                                "original_filename": (p.get("original_filename") or r["filename"] or ""),
                                "status": p.get("status"), "message": p.get("message"),
                                "created_at": r["created_at"], "updated_at": r["updated_at"],
                                "user_id": r["user_id"],
                                "dimensions": (p.get("summary") or {}).get("dimensions")
                                or len(p.get("gdt_dimensions") or []),
                                "material": p.get("material") or None})
                return out
            finally:
                conn.close()


def upload_path(job_id):
    return os.path.join(UPLOAD_DIR, job_id + ".png")


def public_user(row):
    if not row:
        return None
    return {"nickname": row.get("name") or "钉钉用户",
            "unionid": row.get("dingtalk_userid") or row.get("id"),
            "is_admin": row.get("role") == "admin",
            "role": row.get("role"),
            "dingtalk_userid": row.get("dingtalk_userid")}
