# -*- coding: utf-8 -*-
"""反馈工单与附件的持久化层。

与登录、识别任务共用同一个 SQLite（落在发布目录之外，重新发布不丢）。
前端约定：
  - GET  /api/support/feedback?job_id=...        -> {feedback: [record]}
  - GET  /api/support/feedback/<id>              -> {feedback: record}
  - POST /api/support/feedback/<id>/messages     -> {ok, feedback}
  - GET  /api/support/feedback/unread            -> {unread: n}
  - POST /api/jobs/<id>/feedback                 -> {feedback: record}
  - POST /api/feedback/<id>/attachment           -> {ok, attachment}
record 里 created_at / updated_at 是 Unix 秒（前端 ×1000 后格式化）。
"""

import os
import re
import sqlite3
import threading
import time
import uuid

import dingtalk_auth as dta

_LOCK = threading.RLock()

STATUSES = ("pending", "in_progress", "resolved", "ignored")
MAX_ATTACHMENTS = 5
MAX_ATTACHMENT_BYTES = 5 * 1024 * 1024
ALLOWED_MIME = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/webp": ".webp",
    "image/gif": ".gif",
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS feedback (
  feedback_id TEXT PRIMARY KEY,
  job_id TEXT DEFAULT '',
  user_id TEXT DEFAULT '',
  user_name TEXT DEFAULT '',
  rating INTEGER,
  message TEXT DEFAULT '',
  contact TEXT DEFAULT '',
  status TEXT NOT NULL DEFAULT 'pending',
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL,
  user_seen_at REAL DEFAULT 0,
  admin_seen_at REAL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_feedback_user ON feedback(user_id, updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_feedback_job ON feedback(job_id);
CREATE TABLE IF NOT EXISTS feedback_messages (
  message_id TEXT PRIMARY KEY,
  feedback_id TEXT NOT NULL,
  sender_role TEXT NOT NULL DEFAULT 'user',
  user_id TEXT DEFAULT '',
  user_name TEXT DEFAULT '',
  body TEXT NOT NULL,
  created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_fbmsg ON feedback_messages(feedback_id, created_at);
CREATE TABLE IF NOT EXISTS feedback_attachments (
  attachment_id TEXT PRIMARY KEY,
  feedback_id TEXT NOT NULL,
  filename TEXT DEFAULT '',
  mime TEXT DEFAULT '',
  size INTEGER DEFAULT 0,
  rel_path TEXT DEFAULT '',
  created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_fbatt ON feedback_attachments(feedback_id);
"""


def _conn():
    conn = sqlite3.connect(dta.DB_PATH, timeout=15)
    conn.row_factory = sqlite3.Row
    return conn


def _now():
    return time.time()


def _new_id(prefix):
    return "%s-%s-%s" % (prefix, time.strftime("%Y%m%d%H%M%S"), uuid.uuid4().hex[:8])


def files_root():
    return os.path.join(dta.DATA_DIR, "feedback-files")


def init():
    os.makedirs(files_root(), exist_ok=True)
    with _LOCK:
        conn = _conn()
        try:
            conn.executescript(SCHEMA)
            conn.commit()
        finally:
            conn.close()


# ------------------------------------------------------------------ 序列化

def _attachments(conn, feedback_id):
    rows = conn.execute(
        "SELECT * FROM feedback_attachments WHERE feedback_id=? ORDER BY created_at",
        (feedback_id,)).fetchall()
    return [{
        "attachment_id": r["attachment_id"],
        "filename": r["filename"],
        "mime": r["mime"],
        "size": int(r["size"] or 0),
        "url": "/api/feedback/%s/attachment/%s" % (feedback_id, r["attachment_id"]),
        "created_at": int(r["created_at"] or 0),
    } for r in rows]


def _messages(conn, feedback_id):
    rows = conn.execute(
        "SELECT * FROM feedback_messages WHERE feedback_id=? ORDER BY created_at",
        (feedback_id,)).fetchall()
    return [{
        "message_id": r["message_id"],
        "body": r["body"] or "",
        "sender_role": r["sender_role"] or "user",
        "user_name": r["user_name"] or "",
        "created_at": int(r["created_at"] or 0),
    } for r in rows]


def _record(conn, row, with_children=True):
    rec = {
        "feedback_id": row["feedback_id"],
        "job_id": row["job_id"] or "",
        "user_id": row["user_id"] or "",
        "user_name": row["user_name"] or "",
        "rating": row["rating"],
        "message": row["message"] or "",
        "contact": row["contact"] or "",
        "status": row["status"] or "pending",
        "created_at": int(row["created_at"] or 0),
        "updated_at": int(row["updated_at"] or 0),
        "user_unread": 1 if (row["updated_at"] or 0) > (row["user_seen_at"] or 0) else 0,
        "admin_unread": 1 if (row["updated_at"] or 0) > (row["admin_seen_at"] or 0) else 0,
    }
    if with_children:
        rec["messages"] = _messages(conn, rec["feedback_id"])
        rec["attachments"] = _attachments(conn, rec["feedback_id"])
    return rec


# ------------------------------------------------------------------ 工单

def create(user_id, user_name, job_id, message, rating=None, contact=""):
    message = (message or "").strip()
    if not message:
        raise ValueError("请先填写反馈内容。")
    if len(message) > 4000:
        raise ValueError("反馈内容请控制在 4000 字以内。")
    if rating is not None:
        try:
            rating = int(rating)
        except (TypeError, ValueError):
            rating = None
        if rating is not None and not (1 <= rating <= 5):
            rating = None
    fid = _new_id("fb")
    now = _now()
    with _LOCK:
        conn = _conn()
        try:
            conn.execute(
                "INSERT INTO feedback(feedback_id,job_id,user_id,user_name,rating,message,"
                "contact,status,created_at,updated_at,user_seen_at,admin_seen_at) "
                "VALUES(?,?,?,?,?,?,?,'pending',?,?,?,0)",
                (fid, job_id or "", user_id or "", user_name or "", rating, message,
                 (contact or "").strip()[:200], now, now, now))
            conn.commit()
            row = conn.execute("SELECT * FROM feedback WHERE feedback_id=?", (fid,)).fetchone()
            return _record(conn, row)
        finally:
            conn.close()


def get(feedback_id):
    with _LOCK:
        conn = _conn()
        try:
            row = conn.execute("SELECT * FROM feedback WHERE feedback_id=?", (feedback_id,)).fetchone()
            return _record(conn, row) if row else None
        finally:
            conn.close()


def list_for_user(user_id, job_id=None, limit=50):
    sql = "SELECT * FROM feedback WHERE user_id=?"
    args = [user_id or ""]
    if job_id:
        sql += " AND job_id=?"
        args.append(job_id)
    sql += " ORDER BY updated_at DESC LIMIT ?"
    args.append(limit)
    with _LOCK:
        conn = _conn()
        try:
            rows = conn.execute(sql, args).fetchall()
            return [_record(conn, r) for r in rows]
        finally:
            conn.close()


def list_all(status=None, limit=200):
    sql = "SELECT * FROM feedback"
    args = []
    if status:
        sql += " WHERE status=?"
        args.append(status)
    sql += " ORDER BY updated_at DESC LIMIT ?"
    args.append(limit)
    with _LOCK:
        conn = _conn()
        try:
            rows = conn.execute(sql, args).fetchall()
            return [_record(conn, r) for r in rows]
        finally:
            conn.close()


def add_message(feedback_id, role, body, user_id="", user_name="", bump_status=True):
    body = (body or "").strip()
    if not body:
        raise ValueError("回复内容不能为空。")
    if len(body) > 4000:
        raise ValueError("回复内容请控制在 4000 字以内。")
    role = "admin" if role == "admin" else "user"
    now = _now()
    with _LOCK:
        conn = _conn()
        try:
            row = conn.execute("SELECT * FROM feedback WHERE feedback_id=?", (feedback_id,)).fetchone()
            if not row:
                return None
            conn.execute(
                "INSERT INTO feedback_messages(message_id,feedback_id,sender_role,user_id,"
                "user_name,body,created_at) VALUES(?,?,?,?,?,?,?)",
                (_new_id("msg"), feedback_id, role, user_id or "", user_name or "", body, now))
            status = row["status"] or "pending"
            if bump_status:
                if role == "admin":
                    # 管理员回复即视为已受理；已解决/已忽略的工单被追问则重新打开
                    status = "in_progress" if status in ("pending", "ignored", "resolved") else status
                else:
                    status = "pending" if status in ("ignored", "resolved") else status
            conn.execute(
                "UPDATE feedback SET updated_at=?, status=?, "
                "user_seen_at=CASE WHEN ?='user' THEN ? ELSE user_seen_at END, "
                "admin_seen_at=CASE WHEN ?='admin' THEN ? ELSE admin_seen_at END "
                "WHERE feedback_id=?",
                (now, status, role, now, role, now, feedback_id))
            conn.commit()
            row = conn.execute("SELECT * FROM feedback WHERE feedback_id=?", (feedback_id,)).fetchone()
            return _record(conn, row)
        finally:
            conn.close()


def set_status(feedback_id, status):
    if status not in STATUSES:
        raise ValueError("状态只能是 pending / in_progress / resolved / ignored。")
    with _LOCK:
        conn = _conn()
        try:
            row = conn.execute("SELECT * FROM feedback WHERE feedback_id=?", (feedback_id,)).fetchone()
            if not row:
                return None
            conn.execute("UPDATE feedback SET status=?, updated_at=? WHERE feedback_id=?",
                         (status, _now(), feedback_id))
            conn.commit()
            row = conn.execute("SELECT * FROM feedback WHERE feedback_id=?", (feedback_id,)).fetchone()
            return _record(conn, row)
        finally:
            conn.close()


def mark_seen(feedback_id, who="user"):
    col = "user_seen_at" if who == "user" else "admin_seen_at"
    with _LOCK:
        conn = _conn()
        try:
            conn.execute("UPDATE feedback SET %s=? WHERE feedback_id=?" % col, (_now(), feedback_id))
            conn.commit()
        finally:
            conn.close()


def unread_count(user_id):
    with _LOCK:
        conn = _conn()
        try:
            row = conn.execute(
                "SELECT COUNT(*) AS n FROM feedback WHERE user_id=? AND updated_at > user_seen_at",
                (user_id or "",)).fetchone()
            return int(row["n"] or 0)
        finally:
            conn.close()


def admin_unread_count():
    with _LOCK:
        conn = _conn()
        try:
            row = conn.execute(
                "SELECT COUNT(*) AS n FROM feedback WHERE updated_at > admin_seen_at").fetchone()
            return int(row["n"] or 0)
        finally:
            conn.close()


# ------------------------------------------------------------------ 附件

def _safe_ext(filename, mime):
    ext = ALLOWED_MIME.get((mime or "").lower())
    if ext:
        return ext
    m = re.search(r"(\.[A-Za-z0-9]{1,5})$", filename or "")
    ext = (m.group(1) or "").lower() if m else ""
    if ext in (".png", ".jpg", ".jpeg", ".webp", ".gif"):
        return ".jpg" if ext == ".jpeg" else ext
    return ""


def add_attachment(feedback_id, filename, mime, raw):
    if not raw:
        raise ValueError("附件内容为空。")
    if len(raw) > MAX_ATTACHMENT_BYTES:
        raise ValueError("单张截图不能超过 5MB。")
    ext = _safe_ext(filename, mime)
    if not ext:
        raise ValueError("只支持 PNG / JPG / WebP / GIF 图片。")
    with _LOCK:
        conn = _conn()
        try:
            if not conn.execute("SELECT 1 FROM feedback WHERE feedback_id=?", (feedback_id,)).fetchone():
                return None
            n = conn.execute("SELECT COUNT(*) AS n FROM feedback_attachments WHERE feedback_id=?",
                             (feedback_id,)).fetchone()["n"]
            if n >= MAX_ATTACHMENTS:
                raise ValueError("一次最多上传 5 张截图。")
            aid = _new_id("att")
            folder = os.path.join(files_root(), feedback_id)
            os.makedirs(folder, exist_ok=True)
            rel = os.path.join(feedback_id, aid + ext)
            with open(os.path.join(files_root(), rel), "wb") as fh:
                fh.write(raw)
            conn.execute(
                "INSERT INTO feedback_attachments(attachment_id,feedback_id,filename,mime,size,"
                "rel_path,created_at) VALUES(?,?,?,?,?,?,?)",
                (aid, feedback_id, (filename or "")[:200], (mime or "")[:80],
                 len(raw), rel, _now()))
            # 自己传的附件不该把自己标成未读
            now = _now()
            conn.execute("UPDATE feedback SET updated_at=?, user_seen_at=? WHERE feedback_id=?",
                         (now, now, feedback_id))
            conn.commit()
            return {"attachment_id": aid, "filename": (filename or "")[:200],
                    "mime": mime or "", "size": len(raw),
                    "url": "/api/feedback/%s/attachment/%s" % (feedback_id, aid)}
        finally:
            conn.close()


def delete(feedback_id):
    """删除工单：消息、附件记录与磁盘文件一起清掉。"""
    with _LOCK:
        conn = _conn()
        try:
            if not conn.execute("SELECT 1 FROM feedback WHERE feedback_id=?", (feedback_id,)).fetchone():
                return False
            conn.execute("DELETE FROM feedback_messages WHERE feedback_id=?", (feedback_id,))
            conn.execute("DELETE FROM feedback_attachments WHERE feedback_id=?", (feedback_id,))
            conn.execute("DELETE FROM feedback WHERE feedback_id=?", (feedback_id,))
            conn.commit()
        finally:
            conn.close()
    folder = os.path.join(files_root(), feedback_id)
    if os.path.isdir(folder):
        import shutil
        shutil.rmtree(folder, ignore_errors=True)
    return True


def attachment_path(feedback_id, attachment_id):
    with _LOCK:
        conn = _conn()
        try:
            row = conn.execute(
                "SELECT * FROM feedback_attachments WHERE feedback_id=? AND attachment_id=?",
                (feedback_id, attachment_id)).fetchone()
            if not row:
                return None
            p = os.path.join(files_root(), row["rel_path"])
            if not os.path.isfile(p):
                return None
            return p, row["filename"], row["mime"]
        finally:
            conn.close()
