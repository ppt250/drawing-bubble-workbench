# -*- coding: utf-8 -*-
"""物料知识库：把 ERP 导出的物料列表做成可检索的字典，供历史图纸库关联。

数据来源是「物料列表_YYYYMMDD_HHMMSS.csv」（UTF-8 BOM，万级行左右），列名固定：
物料编码/历史编码/索引号/物料名称/规格/物料类型/非标？/重量/物料组/备注/停用/物料来源/
计量单位/默认仓库/库存量/特征项一/特征项二/创建者/创建日期/最后更新/更新日期

设计取舍：
- 量级只有 1 万多行，用 SQLite LIKE 全表扫就够，不引入 FTS（部署环境少一个依赖）。
- 图纸与物料是多对一：一张图纸通常对应一个自制件/成品件，关联结果直接写进 job 的 payload，
  不新建关联表 —— job 已经是 JSON 文档，加字段不影响老数据。
- 重新导入按「物料编码」upsert，不会清掉已有图纸上的关联。
"""
import csv
import io
import os
import sqlite3
import threading

import dingtalk_auth as dta

_LOCK = threading.Lock()
BASE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_CSV = os.path.join(BASE, "data", "materials.csv")

SCHEMA = """
CREATE TABLE IF NOT EXISTS materials (
  code TEXT PRIMARY KEY,
  legacy_code TEXT DEFAULT '',
  index_no TEXT DEFAULT '',
  name TEXT DEFAULT '',
  spec TEXT DEFAULT '',
  type TEXT DEFAULT '',
  weight TEXT DEFAULT '',
  unit TEXT DEFAULT '',
  stock TEXT DEFAULT '',
  disabled TEXT DEFAULT 'N',
  source TEXT DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_mat_name ON materials(name);
CREATE INDEX IF NOT EXISTS idx_mat_legacy ON materials(legacy_code);
"""

# CSV 表头 → 库里字段
COLUMNS = {
    "code": "物料编码",
    "legacy_code": "历史编码",
    "index_no": "索引号",
    "name": "物料名称",
    "spec": "规格",
    "type": "物料类型",
    "weight": "重量",
    "unit": "计量单位",
    "stock": "库存量",
    "disabled": "停用",
}


def _conn():
    conn = sqlite3.connect(dta.DB_PATH, timeout=15)
    conn.row_factory = sqlite3.Row
    return conn


def init():
    """建表；首次启动时若随包带了 data/materials.csv 就自动灌一次。"""
    with _LOCK:
        conn = _conn()
        try:
            conn.executescript(SCHEMA)
            conn.commit()
            n = conn.execute("SELECT COUNT(*) AS c FROM materials").fetchone()["c"]
        finally:
            conn.close()
    if n == 0 and os.path.isfile(DEFAULT_CSV):
        try:
            import_file(DEFAULT_CSV, source="内置物料表")
        except Exception:
            pass
    return n


def _clean(v):
    return (v or "").strip()


def import_file(path_or_bytes, source=""):
    """导入 CSV（路径或 bytes）。返回 {"added","updated","total"}。"""
    if isinstance(path_or_bytes, bytes):
        raw = path_or_bytes
    else:
        with open(path_or_bytes, "rb") as fh:
            raw = fh.read()
    text = raw.decode("utf-8-sig", errors="replace")
    reader = csv.DictReader(io.StringIO(text))
    header = [h.strip() for h in (reader.fieldnames or [])]
    if COLUMNS["code"] not in header:
        raise ValueError("这个 CSV 里没有「物料编码」列，看起来不是物料列表。")

    rows = []
    for rec in reader:
        rec = {(k or "").strip(): v for k, v in rec.items()}
        code = _clean(rec.get(COLUMNS["code"]))
        if not code:
            continue
        rows.append((
            code,
            _clean(rec.get(COLUMNS["legacy_code"])),
            _clean(rec.get(COLUMNS["index_no"])),
            _clean(rec.get(COLUMNS["name"])),
            _clean(rec.get(COLUMNS["spec"])),
            _clean(rec.get(COLUMNS["type"])),
            _clean(rec.get(COLUMNS["weight"])),
            _clean(rec.get(COLUMNS["unit"])),
            _clean(rec.get(COLUMNS["stock"])),
            _clean(rec.get(COLUMNS["disabled"])).upper() or "N",
            source,
        ))
    if not rows:
        raise ValueError("CSV 里没有解析出物料行。")

    with _LOCK:
        conn = _conn()
        try:
            conn.executescript(SCHEMA)
            before = {r["code"] for r in conn.execute("SELECT code FROM materials")}
            conn.executemany(
                "INSERT INTO materials(code,legacy_code,index_no,name,spec,type,weight,unit,stock,disabled,source) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(code) DO UPDATE SET "
                "legacy_code=excluded.legacy_code,index_no=excluded.index_no,name=excluded.name,"
                "spec=excluded.spec,type=excluded.type,weight=excluded.weight,unit=excluded.unit,"
                "stock=excluded.stock,disabled=excluded.disabled,source=excluded.source", rows)
            conn.commit()
            total = conn.execute("SELECT COUNT(*) AS c FROM materials").fetchone()["c"]
        finally:
            conn.close()
    incoming = {r[0] for r in rows}
    return {"added": len(incoming - before), "updated": len(incoming & before), "total": total}


def stats():
    with _LOCK:
        conn = _conn()
        try:
            total = conn.execute("SELECT COUNT(*) AS c FROM materials").fetchone()["c"]
            disabled = conn.execute(
                "SELECT COUNT(*) AS c FROM materials WHERE disabled='Y'").fetchone()["c"]
            types = [dict(r) for r in conn.execute(
                "SELECT type, COUNT(*) AS n FROM materials GROUP BY type ORDER BY n DESC LIMIT 12")]
            return {"total": total, "disabled": disabled, "types": types}
        finally:
            conn.close()


def _row_to_item(r):
    return {"code": r["code"], "legacy_code": r["legacy_code"], "index_no": r["index_no"],
            "name": r["name"], "spec": r["spec"], "type": r["type"], "weight": r["weight"],
            "unit": r["unit"], "stock": r["stock"], "disabled": r["disabled"],
            "label": ("%s %s" % (r["code"], r["name"] or "")).strip()}


def get(code):
    code = _clean(code)
    if not code:
        return None
    with _LOCK:
        conn = _conn()
        try:
            r = conn.execute("SELECT * FROM materials WHERE code=?", (code,)).fetchone()
            return _row_to_item(r) if r else None
        finally:
            conn.close()


def _like(q):
    return "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def search(query, limit=20, include_disabled=True):
    """按物料编码/历史编码/名称/规格模糊搜；支持空格分词（每个词都必须命中）。"""
    q = _clean(query)
    limit = max(1, min(int(limit or 20), 200))
    import re as _re
    tokens = [t for t in _re.split(r"\s+", q) if t]
    with _LOCK:
        conn = _conn()
        try:
            if not tokens:
                rows = conn.execute(
                    "SELECT * FROM materials WHERE disabled!='Y' ORDER BY code LIMIT ?",
                    (limit,)).fetchall()
                return [_row_to_item(r) for r in rows]
            one = ("(code LIKE ? ESCAPE '\\' OR legacy_code LIKE ? ESCAPE '\\' OR "
                   "name LIKE ? ESCAPE '\\' OR spec LIKE ? ESCAPE '\\' OR index_no LIKE ? ESCAPE '\\')")
            sql = "SELECT * FROM materials WHERE " + " AND ".join([one] * len(tokens))
            args = []
            for t in tokens:
                args += [_like(t)] * 5
            if not include_disabled:
                sql += " AND disabled!='Y'"
            sql += (" ORDER BY CASE WHEN code=? THEN 0 WHEN legacy_code=? THEN 1 "
                    "WHEN code LIKE ? ESCAPE '\\' THEN 2 WHEN spec LIKE ? ESCAPE '\\' THEN 3 "
                    "WHEN name LIKE ? ESCAPE '\\' THEN 4 ELSE 5 END, "
                    "disabled='Y', length(spec), length(name), code LIMIT ?")
            args += [q, q, q + "%", q + "%", q + "%", limit]
            rows = conn.execute(sql, args).fetchall()
            return [_row_to_item(r) for r in rows]
        finally:
            conn.close()


def suggest(filename, limit=8):
    """按图纸文件名猜物料：逐个关键词搜，按命中词数量排序。"""
    terms = guess_terms(filename)
    hits, order = {}, []
    for term in terms:
        for it in search(term, limit=6):
            code = it["code"]
            if code not in hits:
                hits[code] = dict(it, matched=[term])
                order.append(code)
            elif term not in hits[code]["matched"]:
                hits[code]["matched"].append(term)
    items = [hits[c] for c in order]
    items.sort(key=lambda d: (-len(d["matched"]), d["disabled"] == "Y", len(d["spec"] or "")))
    return {"terms": terms, "items": items[:max(1, int(limit))]}


def guess_terms(filename):
    """从图纸文件名里抽可用作搜索词的片段，用于打开关联框时给候选建议。

    `DEMO-MAT-001  PART-A(2).pdf` → ["DEMO-PART-A", "DEMO-MAT-001", "DEMO-A"]
    """
    import re
    stem = os.path.splitext(os.path.basename(filename or ""))[0]
    stem = re.sub(r"\(\d+\)", " ", stem)
    stem = re.sub(r"\s+", " ", stem).strip()
    if not stem:
        return []
    out = []
    # 第一段是纯编号时，后半段通常是名称
    parts = stem.split(" ")
    for p in parts:
        p = p.strip()
        if len(p) >= 3 and p not in out:
            out.append(p)
    # 名称里再剥一个型号（字母+数字混合的前缀，如 DEMO-A）
    for p in list(out):
        m = re.match(r"^([A-Za-z]{1,6}\d+[A-Za-z0-9]*)", p)
        if m and m.group(1) != p and m.group(1) not in out:
            out.append(m.group(1))
    return out[:4]
