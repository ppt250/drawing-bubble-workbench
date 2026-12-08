# -*- coding: utf-8 -*-
"""本地复刻版服务：静态站点 + DeepSeek 真实视觉识别接口。

启动：python server.py  然后打开 http://127.0.0.1:8899/app
密钥读取顺序：环境变量 DEEPSEEK_API_KEY > 上级目录 .env.local（不在静态服务根内）。
所有上传图片只保存在本机 uploads/，除 DeepSeek API 外不向其它地方发送。
"""
import base64
import csv
import gzip
import hashlib
import hmac
import io
import json
import mimetypes
import os
import re
import secrets
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from http.server import ThreadingHTTPServer, SimpleHTTPRequestHandler
from urllib.parse import urlparse, parse_qs, unquote
from urllib.request import Request, urlopen

import dingtalk_auth as dta
import app_store as fb
import materials
import ocr_boxes
import recognize
import xlsx_export

ROOT = os.path.dirname(os.path.abspath(__file__))
PARENT = os.path.dirname(ROOT)
STATIC = os.path.join(ROOT, "static")
UPLOADS = os.path.join(ROOT, "uploads")
DEMO_IMG = os.path.join(STATIC, "demo-drawing.png")
ENV_FILE = os.path.join(PARENT, ".env.local")
# 本机双击启动时行为不变：127.0.0.1:8899。
# 发布到托管沙箱时平台会注入 PORT，此时必须绑定 0.0.0.0 才能被反向代理访问。
PORT = int(os.environ.get("PORT") or 8899)
HOST = os.environ.get("JY_HOST") or ("0.0.0.0" if os.environ.get("PORT") else "127.0.0.1")
JOB_ID = "local-demo-001"
DS_MODEL = "deepseek-flash"
# 允许本地/自建网关覆盖（不影响默认线上行为）
DS_URL = os.environ.get("DEEPSEEK_API_URL") or "https://api.deepseek.com/chat/completions"
# 思考型模型会先消耗 token 做推理，给少了会把正文挤掉、返回空 content。
# 实测：deepseek-flash 默认思考强度下，A3 图纸光推理就 1.5 万字符，4000 必被截断。
DS_MAX_TOKENS = 16000
# 单块看似内容少，但模型的思考量取决于「图有多密」而不是「字有多少」：
# 实测 8000 在密集区域仍会被 length 截断，24000 才稳定一次过。
DS_TILE_MAX_TOKENS = 24000
DS_ATTEMPTS = 2
# 图纸识别是「看清 + 抄写」，不需要长思考；low 档能把耗时压到 1/3 且不再截断。
DS_EFFORT = os.environ.get("DEEPSEEK_EFFORT") or "low"
# 识别分块：模型读的是"看不清就漏"，块太大效果会掉。300dpi 下 3x4 块，每块约 1240x880，单字高约 30px。
RECOGNIZE_TILE_ROWS = 3
RECOGNIZE_TILE_COLS = 4
# OCR 只做定位，块可以更小：块越小检测器越不容易把相邻文字并成一行。
OCR_TILE_ROWS = 4
OCR_TILE_COLS = 6
RECOGNIZE_WORKERS = 6
# ---- 集成内核对接（可选）：不配 HUB_URL / HUB_TOKEN 就是完全原来的单机行为 ----
# 三个变量都由集成内核的部署脚本注入，本系统不主动去猜地址。
HUB_URL = (os.environ.get("HUB_URL") or "").strip().rstrip("/")
HUB_TOKEN = os.environ.get("HUB_TOKEN") or ""
HUB_SWEEP_SEC = max(int(os.environ.get("HUB_SWEEP_SEC") or 60), 3)

NOTICE = "图纸识别由 DeepSeek 视觉模型完成；账号与历史记录按钉钉身份隔离。"
PDF_HINT = "PDF 组件未就绪，请把 PDF 导出为 PNG/JPG 后再上传。"
PDF_ONLY_FIRST = "PDF 仅识别第 1 页；其余页请先导出为图片。"

# 识别任务从内存字典改为发布目录外的 SQLite，重启 / 重新发布都不丢。
JOBS = dta.JobStore()
JOBS_LOCK = threading.Lock()

# ---- 请求与配额上限 -------------------------------------------------------
# 图纸原图动辄二三十 MB，但请求体必须先落内存才解析，所以要在读之前就设上限。
MAX_BODY_BYTES = int(os.environ.get("MAX_BODY_BYTES") or 48 * 1024 * 1024)
# 单张图纸上限（沿用 prepare_image 里的判断，这里提到常量便于统一文案）
MAX_IMAGE_BYTES = 20 * 1024 * 1024
# 每个用户每天能提交多少次识别 / 同时最多跑几个：防的是费用失控与误触批量上传。
DAILY_JOB_LIMIT = int(os.environ.get("DAILY_JOB_LIMIT") or 20)
MAX_ACTIVE_JOBS = int(os.environ.get("MAX_ACTIVE_JOBS") or 2)
# PDF 只读第 1 页，但页数太多的文件本身就是攻击面（解析耗内存）。
MAX_PDF_PAGES = int(os.environ.get("MAX_PDF_PAGES") or 200)
# 静态资源白名单：不在表里的扩展名一律 404，避免源码 / 备份文件被当静态文件读走。
STATIC_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".svg": "image/svg+xml",
    ".ico": "image/x-icon",
    ".ttf": "font/ttf",
    ".woff": "font/woff",
    ".woff2": "font/woff2",
}
# 这些是要压缩的类型；图片 / 字体本身已压缩，再压只白烧 CPU。
COMPRESSIBLE = {".html", ".css", ".js", ".json", ".svg"}
_GZIP_CACHE = {}
_GZIP_LOCK = threading.Lock()


class BodyTooLarge(Exception):
    """请求体超过 MAX_BODY_BYTES，在读之前就拒绝。"""


def upload_key():
    """图纸签名密钥：优先环境变量，否则在数据目录里生成一份（不进静态根）。"""
    env = (os.environ.get("UPLOAD_SIGN_KEY") or "").strip()
    if env:
        return env.encode()
    path = os.path.join(dta.DATA_DIR, "upload.key")
    try:
        with open(path, "rb") as fh:
            key = fh.read().strip()
            if key:
                return key
    except OSError:
        pass
    key = secrets.token_hex(32).encode()
    try:
        os.makedirs(dta.DATA_DIR, exist_ok=True)
        with open(path, "wb") as fh:
            fh.write(key)
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
    except OSError:
        pass
    return key


def upload_sig(job_id):
    """给图纸文件名签一个短票。"""
    return hmac.new(upload_key(), job_id.encode(), hashlib.sha256).hexdigest()[:24]


def upload_url(job_id):
    """带票的图纸地址。

    `<img src>` 没法加 X-Session-Id 头，而钉钉内置浏览器的 cookie 又不可靠，
    所以图片这一层不能只靠会话——用「文件名 + 签名」把地址本身做成凭据。
    签名只绑定 job_id，不能换到别的任务上；泄露一条地址也只泄露那一张图。
    """
    return "/uploads/%s.png?t=%s" % (job_id, upload_sig(job_id))


def sign_artifacts(payload):
    """把任务里的图片地址统一换成带票的（历史记录里的旧地址也一并修正）。"""
    for art in payload.get("page_artifacts") or []:
        for key in ("original_image_url", "ocr_image_url"):
            url = str(art.get(key) or "")
            m = re.fullmatch(r"/uploads/([A-Za-z0-9_-]+)\.png(?:\?.*)?", url)
            if m:
                art[key] = upload_url(m.group(1))
    return payload


def access_log(kind, handler, detail=""):
    """只记「谁动了哪张图纸」这类有审计价值的事，不记每个静态请求。"""
    try:
        u = current_user(handler) or {}
        who = u.get("unionid") or u.get("nickname") or "-"
        ip = (handler.headers.get("X-Forwarded-For") or "").split(",")[0].strip() \
            or (handler.client_address[0] if handler.client_address else "-")
        line = "%s\t%s\t%s\t%s\t%s\n" % (
            time.strftime("%Y-%m-%d %H:%M:%S"), kind, who, ip, detail)
        path = os.path.join(dta.DATA_DIR, "access.log")
        os.makedirs(dta.DATA_DIR, exist_ok=True)
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(line)
    except Exception:
        pass


def daily_job_count(user_id):
    try:
        c = dta._conn()
        try:
            row = c.execute(
                "SELECT COUNT(*) FROM jobs WHERE user_id=? AND created_at>=?",
                (user_id, time.strftime("%Y-%m-%d 00:00:00"))).fetchone()
            return int(row[0]) if row else 0
        finally:
            c.close()
    except Exception:
        return 0


def active_job_count(user_id):
    try:
        c = dta._conn()
        try:
            rows = c.execute("SELECT payload FROM jobs WHERE user_id=?", (user_id,)).fetchall()
        finally:
            c.close()
        n = 0
        for r in rows:
            try:
                if json.loads(r["payload"]).get("status") == "running":
                    n += 1
            except Exception:
                pass
        return n
    except Exception:
        return 0


def demo_user():
    """未配钉钉凭据时的本地演示身份（保持原来「打开就能用」的行为）。"""
    return {"nickname": "本地用户", "unionid": "local", "is_admin": False, "role": "member"}


def sid_from_request(handler):
    """会话票：优先 X-Session-Id / ?_sid=，再读 cookie（钉钉内置浏览器 cookie 不稳）。"""
    q = parse_qs(urlparse(handler.path).query)
    sid = (q.get("_sid") or [""])[0].strip()
    if not sid:
        sid = (handler.headers.get("X-Session-Id") or "").strip()
    if not sid:
        raw = handler.headers.get("Cookie") or ""
        for part in raw.split(";"):
            k, _, v = part.strip().partition("=")
            if k == "db_sid":
                sid = v.strip()
                break
    return sid


def current_user(handler):
    if dta.login_mode() == "demo":
        return demo_user()
    return dta.public_user(dta.session_user(sid_from_request(handler)))


def admin_ok(handler):
    # 未配钉钉凭据的本机演示环境没有安全边界，直接放开人员管理，方便预绑定。
    if dta.login_mode() == "demo":
        return True
    return bool((current_user(handler) or {}).get("is_admin"))


def hub_token_ok(handler):
    """
    机器间调用的凭证校验。故意不复用登录态：
    调用方是集成内核，它没有也不需要本系统的用户会话。
    用 compare_digest 而不是 ==，避免按字符比较带来的时序差异。
    """
    from hmac import compare_digest
    if not HUB_TOKEN:
        return False
    return compare_digest(handler.headers.get("X-Hub-Token") or "", HUB_TOKEN)


def set_sid_cookie(handler, sid):
    # 线上经 HTTPS 反向代理；SameSite=None 才能让钉钉内置浏览器 / iframe 带上票。
    # 但 SameSite=None **必须**同时带 Secure，否则浏览器会整条丢掉 cookie——
    # 症状是"从门户点进来是好的、刷一下就退回未登录"，而且日志里一切正常。
    # 判据用**请求本身是不是 https**（反代给的 X-Forwarded-Proto），
    # 不能只看环境变量 PORT：用 systemd/nssm 托管时不会设 PORT，会漏判。
    https = ((handler.headers.get("X-Forwarded-Proto") or "").lower() == "https"
             or bool(os.environ.get("PORT"))
             or os.environ.get("JY_COOKIE_SECURE") == "1")
    if https:
        attrs = "Path=/; HttpOnly; SameSite=None; Secure; Max-Age=%d" % dta.SESSION_TTL
    else:
        attrs = "Path=/; HttpOnly; SameSite=Lax; Max-Age=%d" % dta.SESSION_TTL
    return {"Set-Cookie": "db_sid=%s; %s" % (sid, attrs), "X-Session-Id": sid}


def hub_redeem(ticket, timeout=6):
    """拿门户票去集成内核换身份。成功返回 user dict，失败抛 RuntimeError（原因是人话）。

    为什么要绕一趟服务端：兑换要用 HUB_TOKEN，那个口令一旦下发到页面就等于公开。
    票本身只有 60 秒、只兑换一次、且绑定到本系统（sys=drawing），
    所以即使地址栏被截屏转发，也不能拿去开别的系统的门。
    """
    if not HUB_ON:
        raise RuntimeError("本系统没有配置 HUB_URL / HUB_TOKEN，没法向内核兑换身份")
    if not ticket:
        raise RuntimeError("门户没有带票过来")
    body = json.dumps({"sys": "drawing", "ticket": ticket}, ensure_ascii=False).encode("utf-8")
    req = Request(HUB_URL + "/api/sso/redeem", data=body, method="POST",
                  headers={"Content-Type": "application/json", "X-Hub-Token": HUB_TOKEN})
    obj = {}
    try:
        with urlopen(req, timeout=timeout) as r:
            obj = json.loads(r.read().decode("utf-8"))
    except Exception as exc:
        raw = b""
        try:
            raw = exc.read()            # HTTPError 才有体，里面是内核给的人话原因
        except Exception:
            raw = b""
        try:
            obj = json.loads(raw.decode("utf-8")) if raw else {}
        except Exception:
            obj = {}
        if not obj:
            raise RuntimeError("连不上集成内核（%s）" % exc)
    if not obj.get("ok"):
        raise RuntimeError(str(obj.get("error") or "内核没有认这个人"))
    return obj.get("user") or {}


def api_key():
    # 优先级：环境变量 > 管理员运行时写入（发布目录外）> 随包文件 > 本机上级 .env.local
    key = os.environ.get("DEEPSEEK_API_KEY", "").strip()
    if key:
        return key
    key = dta.read_secret()
    if key:
        return key
    try:
        with open(os.path.join(ROOT, "deepseek_key.local"), "r", encoding="utf-8") as fh:
            v = fh.read().strip()
            if v:
                return v
    except OSError:
        pass
    try:
        with open(ENV_FILE, "r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if line.startswith("DEEPSEEK_API_KEY="):
                    return line.split("=", 1)[1].strip().strip('"').strip("'")
    except OSError:
        pass
    return ""


def ensure_demo_drawing():
    """生成一张自制的示例工程图纸（不复制原站素材）。"""
    if os.path.exists(DEMO_IMG):
        return
    from PIL import Image, ImageDraw, ImageFont

    w, h = 1200, 840
    img = Image.new("RGB", (w, h), "white")
    d = ImageDraw.Draw(img)
    font_path = "C:/Windows/Fonts/msyh.ttc"
    try:
        f18 = ImageFont.truetype(font_path, 18)
        f24 = ImageFont.truetype(font_path, 24)
        f14 = ImageFont.truetype(font_path, 14)
    except OSError:
        f18 = f24 = f14 = ImageFont.load_default()

    ink = (28, 42, 58)
    thin = (120, 140, 160)
    d.rectangle([36, 36, w - 36, h - 36], outline=ink, width=3)
    d.rectangle([48, 48, w - 48, h - 48], outline=thin, width=1)
    box = (250, 210, 890, 570)
    d.rounded_rectangle(box, radius=28, outline=ink, width=4)
    cx, cy = (box[0] + box[2]) // 2, (box[1] + box[3]) // 2
    d.ellipse([cx - 92, cy - 92, cx + 92, cy + 92], outline=ink, width=4)
    for px, py in [(340, 290), (800, 290), (340, 490), (800, 490)]:
        d.ellipse([px - 34, py - 34, px + 34, py + 34], outline=ink, width=3)
    for i in range(150, 1000, 24):
        d.line([i, cy, i + 12, cy], fill=thin, width=1)
        if 180 < i < 620:
            d.line([cx, i, cx, i + 12], fill=thin, width=1)
    d.line([250, 160, 890, 160], fill=ink, width=2)
    d.line([250, 148, 250, 172], fill=ink, width=2)
    d.line([890, 148, 890, 172], fill=ink, width=2)
    d.text((525, 122), "120.00 ±0.10", font=f18, fill=ink)
    d.line([190, 210, 190, 570], fill=ink, width=2)
    d.line([178, 210, 202, 210], fill=ink, width=2)
    d.line([178, 570, 202, 570], fill=ink, width=2)
    d.text((112, 372), "52.00", font=f18, fill=ink)
    d.line([cx + 65, cy - 65, 720, 130, 810, 130], fill=ink, width=2)
    d.ellipse([cx + 59, cy - 71, cx + 71, cy - 59], fill=ink)
    d.text((724, 100), "Ø28 H7", font=f18, fill=ink)
    d.text((80, 690), "本地演示图纸 · 安装板", font=f24, fill=ink)
    d.text((80, 730), "单位: mm   比例: 1:1   本图仅用于界面复刻演示", font=f14, fill=thin)
    tl = (820, 660, w - 48, h - 48)
    d.rectangle(tl, outline=ink, width=2)
    d.line([tl[0], 710, tl[2], 710], fill=ink, width=2)
    d.line([1020, 710, 1020, tl[3]], fill=ink, width=2)
    d.text((840, 676), "示例零件 / 安装板", font=f14, fill=ink)
    d.text((840, 730), "图号 DEMO-001", font=f14, fill=ink)
    d.text((1040, 730), "第 1 / 1 页", font=f14, fill=ink)
    img.save(DEMO_IMG, "PNG")


def demo_job():
    """无密钥时的兜底演示结果。"""
    return {
        "job_id": JOB_ID,
        "status": "done",
        "progress": 100,
        "message": NOTICE,
        "original_filename": "示例图纸.png",
        "summary": {"pages": 1, "ocr_items": 0, "dimensions": 0,
                    "tolerances": 0, "gdt_dimensions": 0, "gdt_candidates": 0},
        "excel_url": "/api/jobs/%s/excel" % JOB_ID,
        "page_artifacts": [{
            "page": 1,
            "original_image_url": "/static/demo-drawing.png",
            "ocr_image_url": "/static/demo-drawing.png",
            "width": 1200, "height": 840, "preprocessed": False,
        }],
        "gdt_dimensions": [], "gdt_candidates": [], "ocr_items": [],
        "annotation_state": {}, "diagnostics": {},
    }


def parse_upload(body, content_type, field="file"):
    """从 multipart/form-data 中取出指定字段名的文件。"""
    m = re.search(r'boundary=(?:"([^"]+)"|([^;\s]+))', content_type or "")
    if not m:
        return None, None
    boundary = (m.group(1) or m.group(2)).strip().encode()
    needle = 'name="%s"' % field
    for part in body.split(b"--" + boundary):
        head, sep, data = part.partition(b"\r\n\r\n")
        if not sep:
            continue
        disp = head.decode("utf-8", "ignore")
        if needle not in disp:
            continue
        if data.endswith(b"\r\n"):
            data = data[:-2]
        fn = re.search(r'filename="([^"]*)"', disp)
        raw_name = fn.group(1) if fn else "upload.png"
        # 兼容 RFC 5987 的 filename*=UTF-8'' 中文名
        if not raw_name:
            alt = re.search(r"filename\*=UTF-8''([^;\r\n]+)", disp, re.I)
            if alt:
                try:
                    from urllib.parse import unquote
                    raw_name = unquote(alt.group(1).strip())
                except Exception:
                    raw_name = "upload.png"
        mime = re.search(r"Content-Type:\s*([^\r\n;]+)", disp, re.I)
        return data, (raw_name or "upload.png")
    return None, None


def part_mime(body, content_type, field="file"):
    """取出该 part 声明的 Content-Type（附件类型校验用）。"""
    m = re.search(r'boundary=(?:"([^"]+)"|([^;\s]+))', content_type or "")
    if not m:
        return ""
    boundary = (m.group(1) or m.group(2)).strip().encode()
    needle = 'name="%s"' % field
    for part in body.split(b"--" + boundary):
        head, sep, _ = part.partition(b"\r\n\r\n")
        if not sep:
            continue
        disp = head.decode("utf-8", "ignore")
        if needle not in disp:
            continue
        ct = re.search(r"Content-Type:\s*([^\r\n]+)", disp, re.I)
        return (ct.group(1).strip().lower() if ct else "")
    return ""


def _decode(raw, filename, pdf_dpi=150, target_long_edge=None):
    """把上传文件解成 PIL 图（不做缩放）。

    target_long_edge：目标长边像素。PDF 按它反算实际渲染倍率，避免大幅面图纸
    （A0 及更长）在 300dpi 下被渲染成几亿像素 —— Pillow 的 decompression-bomb 保护
    （>2×89478485 ≈ 1.79 亿像素）会直接抛异常，整张图纸连打开都失败。
    """
    from PIL import Image
    if filename.lower().endswith(".pdf"):
        try:
            import fitz  # PyMuPDF，可选依赖
        except ImportError:
            raise ValueError(PDF_HINT)
        try:
            doc = fitz.open(stream=raw, filetype="pdf")
            if doc.page_count < 1:
                raise ValueError("这个 PDF 没有可识别的页面")
            page = doc[0]
            rect = page.rect
            zoom = pdf_dpi / 72.0
            long_edge = max(rect.width, rect.height) or 1
            if target_long_edge:
                zoom = min(zoom, target_long_edge / long_edge)
            zoom = max(zoom, 0.2)
            pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), alpha=False)
            # 直接从采样区构造，省掉一次 PNG 编解码，也不会再走一遍像素数检查
            img = Image.frombytes(
                "RGB", (pix.width, pix.height), pix.samples, "raw", "RGB", pix.stride, 1
            )
            doc.close()
            return img
        except ValueError:
            raise
        except Exception as exc:
            raise ValueError("PDF 解析失败：%s" % exc)
    previous_limit = getattr(Image, "MAX_IMAGE_PIXELS", None)
    Image.MAX_IMAGE_PIXELS = max(previous_limit or 0, 200_000_000)
    try:
        img = Image.open(io.BytesIO(raw)).convert("RGB")
    except Image.DecompressionBombError:
        raise ValueError("图片像素过大（超过 2 亿），请压缩或降低分辨率后重新上传。")
    finally:
        Image.MAX_IMAGE_PIXELS = previous_limit
    return img


def prepare_image(raw, filename):
    """界面显示用的图：1600 长边，够看清整体又不拖慢加载。"""
    if len(raw) > 20 * 1024 * 1024:
        raise ValueError("文件超过 20MB 上限，请先压缩后再上传。")
    from PIL import Image
    img = _decode(raw, filename, pdf_dpi=150, target_long_edge=1600)
    img.thumbnail((1600, 1600), Image.LANCZOS)
    return img


def prepare_analysis(raw, filename):
    """识别用的图：PDF 按 300dpi 渲染。

    这一步是精度的前提：A3 图纸整张缩到 1600 宽时，标注文字只有 3~4 像素高，
    模型和 OCR 都读不清，坐标自然乱。300dpi 下单字高约 30 像素，才到可用水平。
    """
    from PIL import Image
    img = _decode(raw, filename, pdf_dpi=300, target_long_edge=5200)
    if max(img.size) > 5200:
        img.thumbnail((5200, 5200), Image.LANCZOS)
    elif max(img.size) < 1600:
        # 位图本来就小：放大一点，检测器对小字更敏感
        ratio = 1600.0 / max(img.size)
        img = img.resize((int(img.width * ratio), int(img.height * ratio)), Image.LANCZOS)
    return img


PROMPT = (
    "你是工程图纸审核助手。读取这张图纸，找出所有尺寸、公差、直径、角度标注。"
    '只输出 JSON，格式：{"items":[{"text":"Ø28 H7","value":"28",'
    '"tolerance":"H7","type":"diameter","x":0.5,"y":0.3}]}，'
    "x/y 是标注文字在图中的相对位置(0-1)，type 取 linear / diameter / angle / radius 之一。"
    "不要输出任何其它文字。"
)


def _ds_post(payload, key):
    req = Request(
        DS_URL,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"},
        method="POST",
    )
    with urlopen(req, timeout=150) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _extract_json(text):
    """宽容解析：容忍代码围栏、前后废话、以及正文后面跟着残缺 JSON 的情况。"""
    t = (text or "").strip()
    if not t:
        return None
    if t.startswith("```"):
        t = re.sub(r"^```(?:json)?", "", t).strip()
        t = re.sub(r"```\s*$", "", t).strip()
    try:
        obj = json.loads(t)
        if isinstance(obj, dict):
            return obj
    except Exception:
        pass
    dec = json.JSONDecoder()
    for i, ch in enumerate(t):
        if ch != "{":
            continue
        try:
            obj, _ = dec.raw_decode(t[i:])
        except Exception:
            continue
        if isinstance(obj, dict) and ("items" in obj or "annotations" in obj):
            return obj
    return None


def call_deepseek(img, key, prompt=None, max_tokens=None, effort=None):
    buf = io.BytesIO()
    img.save(buf, "PNG")
    b64 = base64.b64encode(buf.getvalue()).decode()
    payload = {
        "model": DS_MODEL,
        "messages": [{"role": "user", "content": [
            {"type": "text", "text": prompt or PROMPT},
            {"type": "image_url", "image_url": {"url": "data:image/png;base64," + b64}},
        ]}],
        "max_tokens": max_tokens or DS_MAX_TOKENS,
    }
    effort = DS_EFFORT if effort is None else effort
    if effort:
        payload["reasoning_effort"] = effort
    parsed, reason = None, ""
    for attempt in range(DS_ATTEMPTS):
        data = _ds_post(payload, key)
        choice = (data.get("choices") or [{}])[0]
        msg = choice.get("message") or {}
        finish = str(choice.get("finish_reason") or "")
        content = (msg.get("content") or "").strip()
        # 有些思考型模型会把结果落在 reasoning_content；能捞到 JSON 就用
        alt = (msg.get("reasoning_content") or "").strip()
        for candidate, label in ((content, "正文"), (alt, "推理段")):
            if not candidate:
                continue
            parsed = _extract_json(candidate)
            if parsed is not None:
                break
            reason = "%s不是可解析的 JSON（finish_reason=%s）" % (label, finish or "unknown")
        if parsed is None and not reason:
            reason = "未返回任何内容（finish_reason=%s）" % (finish or "unknown")
        if parsed is not None:
            break
        if attempt < DS_ATTEMPTS - 1:
            time.sleep(1.5 * (attempt + 1))
    if parsed is None:
        raise ValueError(
            "DeepSeek 连续 %d 次未给出可用的识别结果：%s。这是模型侧偶发问题，请重试一次；"
            "图片内容越复杂越容易触发。" % (DS_ATTEMPTS, reason or "原因未知"))

    items = []
    for raw in (parsed.get("items") or parsed.get("annotations") or []):
        if isinstance(raw, str):
            raw = {"text": raw}
        try:
            x = float(raw.get("x", 0.5))
            y = float(raw.get("y", 0.5))
        except (TypeError, ValueError):
            x, y = 0.5, 0.5
        items.append({
            "text": str(raw.get("text") or "").strip(),
            "value": str(raw.get("value") or raw.get("nominal") or "").strip(),
            "tolerance": str(raw.get("tolerance") or "").strip(),
            "type": str(raw.get("type") or "linear").strip(),
            "x": min(max(x, 0.0), 1.0),
            "y": min(max(y, 0.0), 1.0),
        })
    return [it for it in items if it["text"]]


def _ocr_installed():
    """只探测模块是否装上，不初始化 onnx 引擎（避免首页 /api/config 拖慢）。"""
    try:
        import rapidocr_onnxruntime  # noqa: F401
        return True
    except Exception:
        return False


def _has_fitz():
    try:
        import fitz  # noqa: F401
        return True
    except Exception:
        return False


def split_tolerance(text):
    s = (text or "").strip()
    if not s:
        return "", ""
    m = re.fullmatch(r"±\s*([\d.]+)", s)
    if m:
        return "+" + m.group(1), "-" + m.group(1)
    m = re.fullmatch(r"([+\-]?[\d.]+)\s*/\s*([+\-]?[\d.]+)", s)
    if m:
        a, b = m.group(1), m.group(2)
        up = a if a.startswith(("+", "-")) else "+" + a
        low = b if b.startswith(("+", "-")) else "-" + b
        return up, low
    return "", ""


CATEGORY_MAP = {
    "linear": "linear", "diameter": "diameter", "radius": "radius", "angle": "angle",
    "thread": "thread", "gdt": "geometric_tolerance", "note": "other",
}


def reading_order(items):
    """按「从上到下、从左到右」重排标注，让气泡编号符合检验气泡图的阅读习惯。

    识别是按图块逐个跑的，原始顺序天然是乱的（左上角跳到右下角再跳回来），
    直接用枚举值当气泡号，画出来就是 1、47、23、9… 一片散乱。
    这里做行聚类：先按纵向中心排序，纵向差值在一个字高以内的算同一行，
    行内再按横向中心排序，于是编号沿图纸自然流下去。
    """
    def box(it):
        bb = it.get("bbox") or []
        if len(bb) == 4:
            x1, y1, x2, y2 = [float(v) for v in bb]
        else:
            x1 = float(it.get("x", 0.5)) * 1000.0
            y1 = float(it.get("y", 0.5)) * 1000.0
            x2, y2 = x1 + 40.0, y1 + 16.0
        return x1, y1, x2, y2

    measured = []
    for it in items:
        x1, y1, x2, y2 = box(it)
        measured.append((it, x1, y1, x2, y2, (y1 + y2) / 2.0, (x1 + x2) / 2.0, max(4.0, y2 - y1)))

    if not measured:
        return []

    heights = sorted(m[7] for m in measured)
    median_h = heights[len(heights) // 2]

    remaining = sorted(measured, key=lambda m: (m[5], m[6]))
    rows, current, anchor = [], [], None
    for item in remaining:
        # 行容差按"本条自身高度"和"中位字高"里更大的那个算：
        # 长文本（技术要求）比数字高一截，用统一容差会把它单独甩到上一行/下一行，
        # 编号就在同一视觉行里来回跳。
        tol = max(median_h * 0.7, item[7] * 0.7, 6.0)
        if anchor is None or abs(item[5] - anchor) <= tol:
            current.append(item)
            anchor = item[5] if anchor is None else (anchor * (len(current) - 1) + item[5]) / len(current)
        else:
            rows.append(current)
            current, anchor = [item], item[5]
    if current:
        rows.append(current)

    ordered = []
    for row in rows:
        # 行内按左边界升序；横向几乎重合时再用上边界排，避免同列上下颠倒
        for item in sorted(row, key=lambda m: (round(m[1], 1), round(m[2], 1))):
            ordered.append(item[0])
    return ordered


def build_job(job_id, img, items, filename, scale=1.0):
    """items 的 bbox 是识别图（高分辨率）坐标，这里按 scale 换回显示图坐标。"""
    w, h = img.size
    dims, ocrs = [], []
    items = reading_order(items)
    for i, it in enumerate(items, 1):
        bb = it.get("bbox")
        if bb and len(bb) == 4:
            x1, y1, x2, y2 = [float(v) * scale for v in bb]
        else:
            x1 = float(it.get("x", 0.5)) * w
            y1 = float(it.get("y", 0.5)) * h
            x2, y2 = x1 + 40, y1 + 16
        # 框略外扩 1px，前端描边不会压住笔画；同时兜一个最小可点面积
        x1, y1 = max(0.0, x1 - 1), max(0.0, y1 - 1)
        x2, y2 = min(float(w), x2 + 1), min(float(h), y2 + 1)
        if x2 - x1 < 8:
            x2 = min(float(w), x1 + 8)
        if y2 - y1 < 8:
            y2 = min(float(h), y1 + 8)
        bbox = [round(x1), round(y1), round(x2), round(y2)]
        upper, lower = split_tolerance(it.get("tolerance") or it["text"])
        dims.append({
            "page": 1,
            "bubble_number": i,
            "bbox": bbox,
            "text": it["text"],
            "nominal": it.get("value") or it["text"],
            "upper": upper,
            "lower": lower,
            "gage": "",
            "category": CATEGORY_MAP.get(str(it.get("type") or "").lower(), "linear"),
            "annotation_type": it.get("type") or "linear",
            "confidence": 0.9,
            "review_status": "needs_review",
            "source": it.get("source") or DS_MODEL,
        })
        ocrs.append({"page": 1, "text": it["text"], "confidence": 0.9, "bbox": bbox})
    n = len(items)
    tol_count = sum(1 for d in dims if d["upper"] or d["lower"] or "H" in d["text"])
    return {
        "job_id": job_id,
        "status": "done",
        "progress": 100,
        "message": "%s 识别完成，共 %d 项标注" % (DS_MODEL, n),
        "original_filename": filename,
        "summary": {
            "pages": 1, "ocr_items": n, "dimensions": n,
            "tolerances": tol_count, "gdt_dimensions": n, "gdt_candidates": 0,
        },
        "excel_url": "/api/jobs/%s/excel" % job_id,
        "page_artifacts": [{
            "page": 1,
            "original_image_url": upload_url(job_id),
            "ocr_image_url": upload_url(job_id),
            "width": w, "height": h, "preprocessed": False,
        }],
        "gdt_dimensions": dims,
        "gdt_candidates": [],
        "ocr_items": ocrs,
        "annotation_state": {},
        "diagnostics": {},
    }


def run_job(job_id, raw, filename, user_id=""):
    try:
        key = api_key()
        if not key:
            raise RuntimeError("未配置 DeepSeek API Key，请设置 DEEPSEEK_API_KEY 或 .env.local。")
        img = prepare_image(raw, filename)          # 界面显示用（1600 长边）
        analysis = prepare_analysis(raw, filename)  # 识别用（PDF 300dpi）
        scale = img.width / float(analysis.width)
        os.makedirs(dta.UPLOAD_DIR, exist_ok=True)
        img.save(dta.upload_path(job_id), "PNG")
        with JOBS_LOCK:
            job = JOBS.get(job_id)
            if job:
                job["progress"] = 15
                job["message"] = "正在准备识别…"
                JOBS[job_id] = job

        def on_progress(stage, done, total):
            with JOBS_LOCK:
                job = JOBS.get(job_id)
                if not job:
                    return
                if stage == "vlm":
                    job["progress"] = 15 + int(55 * done / max(1, total))
                    job["message"] = "正在逐块识别尺寸标注 %d/%d 区域…" % (done, total)
                else:
                    job["progress"] = 70 + int(20 * done / max(1, total))
                    job["message"] = "正在精确定位标注文字 %d/%d 区域…" % (done, total)
                JOBS[job_id] = job

        started = time.time()
        stats = {}

        def vlm_call(tile):
            return call_deepseek(tile, key, prompt=recognize.TILE_PROMPT,
                                 max_tokens=DS_TILE_MAX_TOKENS)

        items, errors = recognize.analyze(
            analysis, vlm_call,
            tile_rows=RECOGNIZE_TILE_ROWS, tile_cols=RECOGNIZE_TILE_COLS,
            ocr_rows=OCR_TILE_ROWS, ocr_cols=OCR_TILE_COLS,
            on_progress=on_progress, stats=stats)
        if not items:
            raise ValueError("这张图没有识别到尺寸标注。请确认上传的是清晰的工程图纸，"
                             "或框选局部重新识别。")
        result = build_job(job_id, img, items, filename, scale=scale)
        result["diagnostics"] = {
            "source": DS_MODEL, "effort": DS_EFFORT,
            "analysis_size": list(analysis.size), "display_size": list(img.size),
            "reres": round(scale, 4), "stats": stats,
            "elapsed_ms": int((time.time() - started) * 1000),
        }
        if errors:
            result["message"] = (result.get("message") or "") + \
                "（%d 个区域识别失败，可用框选补识别）" % len(errors)
        if filename.lower().endswith(".pdf"):
            result["message"] = (result.get("message") or "") + "（" + PDF_ONLY_FIRST + "）"
        with JOBS_LOCK:
            JOBS.save(job_id, result, user_id=user_id, filename=filename)
    except Exception as exc:
        with JOBS_LOCK:
            JOBS.save(job_id, {
                "job_id": job_id, "status": "failed", "progress": 100,
                "message": str(exc),
            }, user_id=user_id, filename=filename)


REGION_PROMPT = recognize.TILE_PROMPT

REGION_MAX_AREA = 1200000          # 与前端限制一致
REGION_CACHE = {}
REGION_CACHE_LOCK = threading.Lock()
REGION_CACHE_MAX = 200


def region_ocr(job_id, bbox, key):
    """框选局部重新识别：裁剪 → 小图放大 → 调模型 → 坐标映射回整图。"""
    path = dta.upload_path(job_id)
    if not os.path.isfile(path):
        raise ValueError("原图已不在服务器上，请重新上传这张图纸再框选。")
    try:
        box = [float(v) for v in (bbox or [])]
    except (TypeError, ValueError):
        raise ValueError("框选坐标格式不对。")
    if len(box) != 4:
        raise ValueError("框选坐标需要 4 个值。")

    cache_key = (job_id, round(box[0]), round(box[1]), round(box[2]), round(box[3]))
    with REGION_CACHE_LOCK:
        hit = REGION_CACHE.get(cache_key)
    if hit:
        return dict(hit, diagnostics=dict(hit.get("diagnostics") or {}, from_cache=True))

    started = time.time()
    from PIL import Image
    with Image.open(path) as im:
        im = im.convert("RGB")
        W, H = im.size
        x1, x2 = sorted((box[0], box[2]))
        y1, y2 = sorted((box[1], box[3]))
        x1 = max(0.0, min(x1, W)); x2 = max(0.0, min(x2, W))
        y1 = max(0.0, min(y1, H)); y2 = max(0.0, min(y2, H))
        rw, rh = x2 - x1, y2 - y1
        if rw < 8 or rh < 8:
            raise ValueError("框选区域太小，请重新框选。")
        if rw * rh > REGION_MAX_AREA:
            raise ValueError("框选区域过大，请缩小范围后重试。")
        crop = im.crop((int(x1), int(y1), int(x2), int(y2)))
        # 小区域放大，提升细笔画与小字的可读性
        scale = 1.0
        longest = max(crop.size)
        if longest < 900:
            scale = min(3.0, 900.0 / max(1, longest))
            crop = crop.resize((max(1, int(crop.width * scale)),
                                max(1, int(crop.height * scale))), Image.LANCZOS)

    items = call_deepseek(crop, key, prompt=REGION_PROMPT)

    # 框选也一样：模型给语义，OCR 给精确框
    def to_tile(it):
        return {"text": it["text"], "type": it.get("type") or "",
                "x": float(it["x"]) * crop.width, "y": float(it["y"]) * crop.height}

    tile_items = [to_tile(it) for it in items if it.get("text")]
    ocr_items = ocr_boxes.read(crop)
    paired, unmatched, _used = recognize.match_items(tile_items, ocr_items,
                                                     radius=max(40.0, max(crop.size) * 0.06))
    heights = sorted(b[3] - b[1] for b in (o["bbox"] for o in ocr_items)) or [22]
    char_h = float(heights[len(heights) // 2])

    dims, ocrs = [], []
    for it in paired + unmatched:
        if it.get("bbox"):
            bx1, by1, bx2, by2 = it["bbox"]
            box_px = [round(x1 + bx1 / scale), round(y1 + by1 / scale),
                      round(x1 + bx2 / scale), round(y1 + by2 / scale)]
        else:
            px, py = it["x"] / scale, it["y"] / scale
            w_est = max(18.0, len(it["text"]) * char_h * 0.62 / scale)
            h_est = char_h / scale
            box_px = [round(x1 + px - w_est / 2), round(y1 + py - h_est / 2),
                      round(x1 + px + w_est / 2), round(y1 + py + h_est / 2)]
        upper, lower = split_tolerance(it["text"])
        dims.append({
            "page": 1,
            "bbox": box_px,
            "text": it["text"],
            "source_text": it["text"],
            "nominal": it["text"],
            "upper": upper,
            "lower": lower,
            "unit": "mm",
            "gage": "",
            "category": CATEGORY_MAP.get(str(it.get("type") or "").lower(), "linear"),
            "annotation_type": it.get("type") or "linear",
            "confidence": 0.9,
            "review_status": "needs_review",
            "source": DS_MODEL + " · 区域",
        })
        ocrs.append({"page": 1, "text": it["text"], "confidence": 0.9, "bbox": box_px})

    result = {
        "ocr_items": ocrs,
        "gdt_dimensions": dims,
        "region": {"bbox": [round(x1), round(y1), round(x2), round(y2)],
                   "scale": round(scale, 2), "image_size": [W, H]},
        "diagnostics": {"elapsed_ms": int((time.time() - started) * 1000),
                        "from_cache": False, "source": DS_MODEL},
    }
    with REGION_CACHE_LOCK:
        if len(REGION_CACHE) > REGION_CACHE_MAX:
            REGION_CACHE.clear()
        REGION_CACHE[cache_key] = result
    return result


def csv_for_job(job):
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["编号", "页码", "标注文本", "名义值", "上偏差", "下偏差", "分类", "量具", "审核", "识别来源"])
    for d in job.get("gdt_dimensions", []):
        writer.writerow([
            d.get("bubble_number", ""), d.get("page", 1), d.get("text", ""),
            d.get("nominal", ""), d.get("upper", ""), d.get("lower", ""),
            d.get("category", ""), xlsx_export.cn_gage(d.get("gage")),
            d.get("review_status", ""), d.get("source", ""),
        ])
    return "\ufeff" + buf.getvalue()


# ---------------------------------------------------------------- 集成内核：事件出口
# 为什么是「服务端定时扫描」而不是「前端操作时上报」：
#   1. 工单的状态变更不只发生在页面上——管理员可以直接打后台接口处理，
#      前端根本不知道这件事，也就没有任何机会上报。
#   2. 没人打开页面时，前端连"我该上报"都没机会说。
# 所以事件的产生权必须落在服务端，前端不参与。
# 约束与会议看板保持一致：只读不写、游标落盘、失败不推进游标、同一时刻只跑一轮。

# 已闭环的工单只登记、不发事件：待办里不该出现已经处理完的事。
# 判据是"当前状态取值"而不是"曾经发过"——因为工单可能被重新打开，
# 那时必须补发事件，否则待办里就永远看不见它了。
HUB_CLOSED = ("resolved", "ignored")
HUB_ON = bool(HUB_URL and HUB_TOKEN)
HUB_CURSOR_PATH = os.path.join(dta.DATA_DIR, "hub-cursor.json")
_HUB_LOCK = threading.Lock()
_HUB_STATE = {"lastRun": 0, "lastError": "", "rounds": 0, "pushed": 0,
              "lastIds": [], "skipped": 0}


def hub_cursor_load():
    try:
        with open(HUB_CURSOR_PATH, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def hub_cursor_save(cur):
    os.makedirs(os.path.dirname(HUB_CURSOR_PATH), exist_ok=True)
    tmp = HUB_CURSOR_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(cur, fh, ensure_ascii=False)
    os.replace(tmp, HUB_CURSOR_PATH)   # 原子替换：中途断电不会留下半截文件


def hub_scan(cur):
    """
    比对出"自上次推送以来发生了变化"的工单。

    指纹 = 状态 + updated_at。set_status / add_message 每次都会推进 updated_at，
    所以一次真实变更必然改变指纹。版本号跟着指纹变，用来拼 event_id，
    避免"改回原值"算出的 id 与历史完全相同而被下游当成重复投递丢掉。
    """
    events, changed, live = [], False, set()
    rows = fb.list_all(limit=500)
    for rec in rows:
        fid = rec.get("feedback_id")
        if not fid:
            continue
        live.add(fid)
        fp = "%s\x01%s" % (rec.get("status") or "", rec.get("updated_at") or "")
        ent = cur.get(fid) or {}
        if ent.get("fp") == fp:
            continue
        ver = int(ent.get("v") or 0) + 1
        cur[fid] = {"fp": fp, "v": ver}
        changed = True
        if (rec.get("status") or "") in HUB_CLOSED:
            continue                   # 只登记，不推送
        events.append({
            "event_id": "drawing.%s.v%d.%s" % (fid, ver, abs(hash(fp)) % 999983),
            "topic": "feedback.updated" if ent else "feedback.created",
            "biz_id": "DRAW-FB-%s" % fid,
            "payload": {
                "src": "drawing", "id": fid,
                "job_id": rec.get("job_id") or "",
                "reporter": rec.get("user_name") or "",
                "rating": rec.get("rating"),
                "message": (rec.get("message") or "")[:500],
                "status": rec.get("status") or "",
                "created_at": rec.get("created_at"),
                "updated_at": rec.get("updated_at"),
            },
        })
    # 工单被删掉后，它的游标项会永远留着，越积越多。
    # 但只有"这一屏就是全量"时才敢清：如果刚好撞上 500 条上限，
    # 清掉的是仍存在、只是被截断在外的工单，下一轮会被当成新工单重推。
    if len(rows) < 500:
        for stale in [k for k in cur if k not in live]:
            cur.pop(stale, None)
            changed = True
    return events, changed


def hub_sweep(reason="timer"):
    """
    跑一轮：算变化 → 推内核 → 成功才推进游标。
    推送失败时**不落盘游标**，下一轮会算出同样的变化重推，不丢。
    """
    if not HUB_ON:
        return {"ok": False, "error": "未配置 HUB_URL / HUB_TOKEN"}
    if not _HUB_LOCK.acquire(blocking=False):
        # 定时器与手动触发撞车时直接让路：两轮同时跑会把同一变更推两次
        return {"ok": True, "skipped": "上一轮还在跑"}
    try:
        cur = hub_cursor_load()
        events, changed = hub_scan(cur)
        if not events:
            if changed:
                hub_cursor_save(cur)
            _HUB_STATE.update({"lastRun": int(time.time()), "lastError": "",
                               "pushed": 0, "lastIds": [], "skipped": 1})
            return {"ok": True, "accepted": 0, "events": 0}
        body = json.dumps({"source": "drawing", "events": events},
                          ensure_ascii=False).encode("utf-8")
        req = Request(HUB_URL + "/api/ingest/batch", data=body, method="POST",
                      headers={"Content-Type": "application/json",
                               "X-Hub-Token": HUB_TOKEN})
        with urlopen(req, timeout=15) as resp:
            raw = resp.read().decode("utf-8", "replace")
            if resp.status >= 300:
                raise RuntimeError("内核返回 HTTP %d: %s" % (resp.status, raw[:200]))
        res = json.loads(raw or "{}")
        # 内核是"逐条处理、单条失败不影响整体"的语义。只看状态码会把 failed
        # 的事件当成已送达，游标一推进就再也不会重发 —— 这就是静默丢数据。
        if int(res.get("failed") or 0) > 0:
            raise RuntimeError("内核有 %d 条未入库: %s" % (res["failed"], raw[:200]))
        hub_cursor_save(cur)
        _HUB_STATE.update({"lastRun": int(time.time()), "lastError": "",
                           "rounds": _HUB_STATE["rounds"] + 1,
                           "pushed": len(events), "skipped": 0,
                           "lastIds": [e["biz_id"] for e in events][:10]})
        print("[hub↻] 扫描(%s) %d 条 → %s（新增 %s 重复 %s）"
              % (reason, len(events), resp.status,
                 res.get("accepted"), res.get("duplicated")), flush=True)
        return {"ok": True, "accepted": res.get("accepted"), "events": len(events)}
    except Exception as exc:
        _HUB_STATE.update({"lastRun": int(time.time()),
                           "lastError": str(exc)[:300]})
        print("[hub↻] 扫描失败：%s" % exc, flush=True)
        return {"ok": False, "error": str(exc)[:300]}
    finally:
        _HUB_LOCK.release()


def hub_loop():
    # 启动先补跑一轮：把停机期间发生的变更补上，否则要等满一个周期
    time.sleep(2)
    hub_sweep("startup")
    while True:
        time.sleep(HUB_SWEEP_SEC)
        hub_sweep("timer")


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=ROOT, **kwargs)

    def log_message(self, fmt, *args):
        pass

    def _send(self, body, content_type, status=200, extra=None):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        # 统一安全头：禁 MIME 嗅探、不把地址栏当子资源来源、
        # 允许被门户 iframe 嵌入（frame-ancestors 放开，不做点击劫持防护的收紧）。
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "strict-origin-when-cross-origin")
        self.send_header("Content-Security-Policy",
                         "default-src 'self' data: blob:; "
                         "img-src 'self' data: blob:; "
                         "style-src 'self' 'unsafe-inline'; "
                         # workbench-3d.js 用动态 import 从 jsdelivr 取 three.module.js，
                         # 只放这一个域名；后续自托管该文件后可以收掉。
                         "script-src 'self' 'unsafe-inline' 'unsafe-eval' https://cdn.jsdelivr.net; "
                         "connect-src 'self' https://cdn.jsdelivr.net; font-src 'self' data:; "
                         "base-uri 'self'; frame-ancestors *")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj, status=200, extra=None):
        self._send(json.dumps(obj, ensure_ascii=False), "application/json; charset=utf-8",
                   status, extra)

    def _drain(self):
        """读请求体，但设上限：Content-Length 是客户端说了算的，不能直接信。"""
        raw_len = self.headers.get("Content-Length") or "0"
        try:
            n = int(raw_len)
        except ValueError:
            n = 0
        if n > MAX_BODY_BYTES:
            # 不读、不缓存，直接拒；否则一个大文件就能把进程内存打满。
            self.close_connection = True
            raise BodyTooLarge(n)
        return self.rfile.read(n) if n else b""

    def _serve_file(self, relpath, extra=None, cache="no-cache", base=None):
        """静态文件统一出口：白名单扩展名 + 根目录约束 + gzip。"""
        rel = unquote(relpath).lstrip("/")
        if ".." in rel.split("/") or "\\" in rel:
            return self._send("forbidden", "text/plain; charset=utf-8", 403)
        base = base or STATIC
        fp = os.path.normpath(os.path.join(base, rel))
        if not fp.startswith(base + os.sep):
            # 只有 static/ 下的东西能被当静态文件读，源码 / 凭据 / 数据库一律不在此列
            return self._send("forbidden", "text/plain; charset=utf-8", 403)
        ext = os.path.splitext(fp)[1].lower()
        if ext not in STATIC_TYPES:
            return self._send("forbidden", "text/plain; charset=utf-8", 403)
        if not os.path.isfile(fp):
            return self._send("not found", "text/plain; charset=utf-8", 404)
        try:
            st = os.stat(fp)
            with open(fp, "rb") as fh:
                body = fh.read()
        except OSError:
            return self._send("not found", "text/plain; charset=utf-8", 404)
        # 校验器：没带版本号的资源（logo、字体）靠它走 304，省掉重复下载
        etag = '"%x-%x"' % (int(st.st_mtime), st.st_size)
        if (self.headers.get("If-None-Match") or "").strip() == etag:
            self.send_response(304)
            self.send_header("ETag", etag)
            self.send_header("Cache-Control", cache)
            self.end_headers()
            return None
        headers = {"Cache-Control": cache,
                   "ETag": etag,
                   "Last-Modified": self.date_time_string(int(st.st_mtime))}
        if ext in COMPRESSIBLE and "gzip" in (self.headers.get("Accept-Encoding") or ""):
            body = self._gzip_cached(fp, body)
            headers["Content-Encoding"] = "gzip"
            headers["Vary"] = "Accept-Encoding"
        headers.update(extra or {})
        return self._send(body, STATIC_TYPES[ext], 200, headers)

    def _gzip_cached(self, fp, body):
        """按 mtime+size 缓存压缩结果，避免每次请求都重压 400KB 的 app.js。"""
        try:
            st = os.stat(fp)
            key = (fp, int(st.st_mtime), st.st_size)
        except OSError:
            return gzip.compress(body, 6)
        with _GZIP_LOCK:
            hit = _GZIP_CACHE.get(key)
        if hit:
            return hit
        out = gzip.compress(body, 6)
        with _GZIP_LOCK:
            if len(_GZIP_CACHE) > 64:
                _GZIP_CACHE.clear()
            _GZIP_CACHE[key] = out
        return out

    def _serve_upload(self, parsed):
        """图纸原图：签名票 或（会话 + 归属）通过才给。

        这道门以前是缺的：文件名正则过了就直接从 uploads/ 读盘，
        于是任何拿到分享链接的人都能按 job_id 把别人的图纸原图拉走。
        """
        fn = os.path.basename(parsed.path)
        m = re.fullmatch(r"([A-Za-z0-9_-]+)\.png", fn)
        if not m:
            return self._send("forbidden", "text/plain; charset=utf-8", 403)
        jid = m.group(1)
        token = (parse_qs(parsed.query).get("t") or [""])[0].strip()
        signed = bool(token) and hmac.compare_digest(token, upload_sig(jid))
        if not signed and not (current_user(self) and self.job_allowed(jid)):
            access_log("upload-denied", self, jid)
            return self._send("forbidden", "text/plain; charset=utf-8", 403)
        # 注意用 dta.UPLOAD_DIR：发布环境的图上存在数据目录里，不在项目目录的 uploads/
        fp = os.path.join(dta.UPLOAD_DIR, fn)
        if not os.path.isfile(fp):
            return self._send("not found", "text/plain; charset=utf-8", 404)
        try:
            with open(fp, "rb") as fh:
                body = fh.read()
        except OSError:
            return self._send("not found", "text/plain; charset=utf-8", 404)
        access_log("upload", self, jid)
        # 图片可以放心让浏览器缓存：名字里带 job_id，内容不会变。
        return self._send(body, "image/png", 200,
                          {"Cache-Control": "private, max-age=86400"})

    def _hub_sso(self, parsed):
        """门户免登入口：?ticket= 一次性票 → 换成本系统会话 → 回工作台首页。

        身份不自己造：兑换成功后仍交给 dta.identify() 按钉钉 userid 认人，
        缺号按 auto_provision 自动建号。不另写一套建号逻辑，
        否则"从门户进来的"和"从钉钉进来的"会变成两拨人。
        """
        qs = parse_qs(parsed.query)
        ticket = (qs.get("ticket") or [""])[0].strip()
        try:
            info = hub_redeem(ticket)
            uid = str(info.get("user_id") or "").strip()
            if not uid:
                raise RuntimeError("内核返回里没有 user_id")
            u = dta.identify(uid, str(info.get("name") or ""))
            sid = dta.create_session(u["id"])
        except Exception as exc:
            msg = str(exc).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            html = ("<!doctype html><html lang='zh-CN'><meta charset='utf-8'>"
                    "<meta name='viewport' content='width=device-width,initial-scale=1'>"
                    "<title>没能从门户进入</title>"
                    "<body style='background:#f5f6f8;color:#2b3440;font:14px/1.7 "
                    "\"Microsoft YaHei\",sans-serif;display:flex;align-items:center;"
                    "justify-content:center;height:100vh;margin:0;padding:20px'>"
                    "<div style='background:#fff;border:1px solid #e3e6ea;border-radius:14px;"
                    "padding:26px 22px;max-width:360px;text-align:center'>"
                    "<div style='font-size:16px;font-weight:600;color:#16324f;margin-bottom:8px'>"
                    "没能从门户进入</div>"
                    "<div style='font-size:12px;color:#e8493a;word-break:break-all'>%s</div>"
                    "<div style='font-size:12px;color:#98a1ac;margin-top:10px'>"
                    "回到门户重新点一次（票只能用一次）</div>"
                    "<a href='/app' style='display:block;margin-top:16px;padding:10px;"
                    "border-radius:10px;background:#2f6fed;color:#fff;text-decoration:none;"
                    "font-size:13px'>直接进入工作台</a></div></body></html>") % msg
            return self._send(html, "text/html; charset=utf-8", 200)
        extra = set_sid_cookie(self, sid)
        extra["Location"] = "/app"
        return self._send("", "text/html; charset=utf-8", 302, extra=extra)

    def job_allowed(self, jid):
        """钉钉模式下按人隔离识别任务；未配凭据的演示模式不设限。"""
        if dta.login_mode() == "demo":
            return True
        u = current_user(self) or {}
        if u.get("is_admin"):
            return True
        owner = JOBS.owner(jid)
        return owner in (None, "", u.get("unionid"))

    def _api(self, method):
        path = urlparse(self.path).path
        try:
            body = self._drain() if method in ("POST", "PUT", "DELETE") else b""
        except BodyTooLarge as exc:
            access_log("body-too-large", self, "%s %s" % (method, path))
            return self._json({"error": "上传内容过大（%d MB），请压缩或拆分后再试。"
                                        % (int(exc.args[0]) // (1024 * 1024))}, 413)
        ctype = self.headers.get("Content-Type") or ""

        if method == "GET":
            if path == "/api/health":
                # 统一健康端点：集成内核 / 门户页靠它判断"这个系统还活着吗"。
                # 只回最小信息，不碰数据库、不初始化 OCR，保证永远快速返回。
                return self._json({
                    "ok": True,
                    "app": "图纸智标",
                    "time": time.strftime("%Y-%m-%dT%H:%M:%S"),
                })
            if path == "/api/hub/sweep-status":
                # 让内核/运维能回答"这个系统到底有没有在自己服务端扫事件"。
                # 细节（错误信息、推了哪几条）要带密钥才给，避免对外开放时泄露内网地址。
                trusted = hub_token_ok(self)
                out = {"serverOn": HUB_ON, "intervalSec": HUB_SWEEP_SEC,
                       "rounds": _HUB_STATE["rounds"], "pushed": _HUB_STATE["pushed"],
                       "lastRun": _HUB_STATE["lastRun"]}
                if trusted:
                    out["lastIds"] = _HUB_STATE["lastIds"]
                    out["lastError"] = _HUB_STATE["lastError"]
                return self._json(out)
            if path == "/api/whoami":
                # 身份自检。存在的理由很具体：后台工单页 403 时，人只会看到
                # "需要管理员权限"，看不出是「没登录」「登录了但不是管理员」
                # 还是「系统里一个管理员都没有」。把判定依据摆出来，
                # 403 才是个能自己解决的提示，而不是一句拒绝。
                u = current_user(self) or {}
                conf = dta.config()
                admins = 0
                try:
                    c = dta._conn()
                    admins = c.execute("SELECT COUNT(*) FROM users WHERE active=1 AND role='admin'"
                                       ).fetchone()[0]
                    c.close()
                except Exception:
                    pass
                is_admin = bool(u.get("is_admin")) or admin_ok(self)
                if not conf.get("admin_userids") and admins == 0:
                    hint = ("系统里还没有管理员。用钉钉登录一次即可（bootstrap_admin 已开，"
                            "首个登录者会被自动提为管理员）；或由管理员把 userid 写进 "
                            "dingtalk.json 的 admin_userids。")
                elif not u:
                    hint = "还没登录。请用钉钉打开本应用完成免登。"
                elif not is_admin:
                    hint = "已登录但不是管理员。请把 userid %s 加进 dingtalk.json 的 admin_userids。" \
                           % (u.get("dingtalk_userid") or "")
                else:
                    hint = "你是管理员，可以进 /api/admin/feedback。"
                return self._json({
                    "ok": True, "login_mode": dta.login_mode(),
                    "me": u or None,
                    "admin": {"configured_userids": conf.get("admin_userids") or [],
                              "bootstrap_admin": conf.get("bootstrap_admin", True),
                              "admins_in_db": admins,
                              "can_enter_admin_pages": is_admin,
                              "hint": hint},
                })
            if path == "/api/config":
                # 登录页要它来渲染（认出是不是钉钉登录），所以不能整段要求登录。
                # 但以前把「本机数据目录绝对路径」和「物料库总量/分类计数」也一起
                # 给出去了 —— 那属于内网巡检信息，不该对匿名可见。
                out = {
                    "default_ocr_provider": "rapidocr+deepseek",
                    "vision_model": DS_MODEL,
                    "deepseek_ready": bool(api_key()),
                    "gdt_symbols": {},
                    "recognizer": {
                        "pipeline": "ocr-locate+vlm-semantic",
                        "ocr": "ready" if _ocr_installed() else "unavailable",
                        "pdf": "ready" if _has_fitz() else "unavailable",
                    },
                    "auth": {"mode": dta.login_mode(), "dingtalk_ready": dta.ready()},
                }
                if current_user(self):
                    out["materials"] = materials.stats()
                    out["storage"] = {"persistent": True, "dir": dta.DATA_DIR}
                return self._json(out)
            if path == "/api/health/ocr":
                # 真初始化一次 OCR 引擎：模块能 import 不代表 onnx 模型能加载
                started = time.time()
                try:
                    ready = ocr_boxes.available()
                except Exception as exc:
                    return self._json({"ocr": False, "error": str(exc)[:200]})
                return self._json({
                    "ocr": bool(ready),
                    "engine": "rapidocr_onnxruntime",
                    "init_ms": int((time.time() - started) * 1000),
                })
            if path == "/api/auth/status":
                u = current_user(self)
                return self._json({
                    "mode": dta.login_mode(),
                    "authenticated": bool(u),
                    "user": u,
                    # corpid / Client ID 不是密钥，前端 JSAPI 免登需要它们
                    "corpid": dta.config()["corpid"] if dta.ready() else "",
                    "client_id": dta.config()["appkey"] if dta.ready() else "",
                    "deepseek_ready": bool(api_key()),
                })
            if path == "/api/auth/me":
                u = current_user(self)
                if not u:
                    return self._json({"authenticated": False, "user": None,
                                       "sample_experience": False, "login_required": True}, 401)
                return self._json({"authenticated": True, "user": u,
                                   "sample_experience": False})
            if path == "/api/admin/users":
                if not admin_ok(self):
                    return self._json({"error": "需要管理员权限"}, 403)
                return self._json({"users": dta.list_users(), "mode": dta.login_mode()})
            if path == "/api/admin/secret":
                if not admin_ok(self):
                    return self._json({"error": "需要管理员权限"}, 403)
                # 只回是否配置，绝不回密钥内容
                return self._json({"configured": bool(api_key()),
                                   "runtime_set": bool(dta.read_secret())})
            if path == "/api/jobs":
                u = current_user(self) or {}
                # 钉钉模式下没登录就是 401。这里曾经直接落到 uid=None，
                # 而 JobStore.list(None) 的语义是「返回全表」——匿名即可列出所有人的任务。
                if dta.login_mode() == "dingtalk" and not u:
                    return self._json({"error": "登录已失效，请重新用钉钉登录"}, 401)
                uid = u.get("unionid") if dta.login_mode() == "dingtalk" else None
                rows = JOBS.list(user_id=uid)
                return self._json({"jobs": rows, "total": len(rows)})
            # ------------------------------------------------ 物料知识库
            if path == "/api/materials/stats":
                if not current_user(self):
                    return self._json({"error": "登录已失效，请重新用钉钉登录"}, 401)
                return self._json(materials.stats())
            if path == "/api/materials/search":
                if not current_user(self):
                    return self._json({"error": "登录已失效，请重新用钉钉登录"}, 401)
                qs = parse_qs(urlparse(self.path).query)
                q = (qs.get("q") or [""])[0]
                try:
                    limit = int((qs.get("limit") or ["20"])[0])
                except ValueError:
                    limit = 20
                items = materials.search(q, limit=limit)
                return self._json({"items": items, "query": q, "count": len(items)})
            if path == "/api/materials/suggest":
                if not current_user(self):
                    return self._json({"error": "登录已失效，请重新用钉钉登录"}, 401)
                qs = parse_qs(urlparse(self.path).query)
                fn = (qs.get("filename") or [""])[0]
                return self._json(materials.suggest(fn))
            if path == "/api/sample-drawing":
                ensure_demo_drawing()
                with open(DEMO_IMG, "rb") as fh:
                    return self._send(fh.read(), "image/png")
            m = re.fullmatch(r"/api/jobs/([^/]+)/excel", path)
            if m:
                jid = m.group(1)
                if not self.job_allowed(jid):
                    return self._json({"error": "无权查看该任务"}, 403)
                with JOBS_LOCK:
                    job = JOBS.get(jid)
                if not job and jid == JOB_ID:
                    job = demo_job()
                if not job:
                    return self._json({"error": "任务不存在"}, 404)
                # 原站是两套带版式的 Excel 模板，不再是扁平 CSV
                qs = parse_qs(urlparse(self.path).query)
                template = (qs.get("template") or ["size_report"])[0]
                if template not in ("size_report", "standard"):
                    template = "size_report"
                try:
                    data = xlsx_export.build(
                        job, template,
                        inspector=((current_user(self) or {}).get("nickname") or ""))
                except Exception as exc:
                    return self._json({"error": "生成 Excel 失败：%s" % exc}, 500)
                from urllib.parse import quote
                name = xlsx_export.filename(job, template)
                return self._send(
                    data,
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    extra={"Content-Disposition": "attachment; filename*=UTF-8''%s" % quote(name)})
            m = re.fullmatch(r"/api/jobs/([^/]+)", path)
            if m:
                jid = m.group(1)
                if not self.job_allowed(jid):
                    return self._json({"error": "无权查看该任务"}, 403)
                with JOBS_LOCK:
                    job = JOBS.get(jid)
                    if job:
                        # 存库的是历史地址，读出来时补签，避免旧任务没有票
                        return self._json(sign_artifacts(dict(job)))
                if jid == JOB_ID:
                    return self._json(demo_job())
                return self._json({"error": "任务不存在"}, 404)
            if path == "/api/support/feedback/unread":
                u = current_user(self) or {}
                if not u:
                    return self._json({"unread": 0})
                return self._json({"unread": fb.unread_count(u.get("unionid") or "")})
            m = re.fullmatch(r"/api/support/feedback/([^/]+)", path)
            if m:
                u = current_user(self) or {}
                if not u:
                    return self._json({"error": "登录已失效，请重新用钉钉登录"}, 401)
                rec = fb.get(m.group(1))
                if not rec:
                    return self._json({"error": "工单不存在"}, 404)
                is_admin = bool(u.get("is_admin"))
                if not is_admin and rec["user_id"] != (u.get("unionid") or ""):
                    return self._json({"error": "无权查看该工单"}, 403)
                # 本人看就标用户已读，管理员看就标管理员已读；两种身份可能同时成立
                if rec["user_id"] == (u.get("unionid") or ""):
                    fb.mark_seen(rec["feedback_id"], "user")
                if is_admin:
                    fb.mark_seen(rec["feedback_id"], "admin")
                rec = fb.get(rec["feedback_id"]) or rec
                return self._json({"feedback": rec})
            if path == "/api/support/feedback":
                u = current_user(self) or {}
                if not u:
                    return self._json({"error": "登录已失效，请重新用钉钉登录"}, 401)
                qs = parse_qs(urlparse(self.path).query)
                job_id = (qs.get("job_id") or [""])[0]
                recs = fb.list_for_user(u.get("unionid") or "", job_id or None)
                return self._json({"feedback": recs, "total": len(recs)})
            m = re.fullmatch(r"/api/feedback/([^/]+)/attachment/([^/]+)", path)
            if m:
                u = current_user(self) or {}
                if not u:
                    return self._json({"error": "登录已失效，请重新用钉钉登录"}, 401)
                rec = fb.get(m.group(1))
                if not rec:
                    return self._json({"error": "工单不存在"}, 404)
                if not u.get("is_admin") and rec["user_id"] != (u.get("unionid") or ""):
                    return self._json({"error": "无权查看该附件"}, 403)
                found = fb.attachment_path(m.group(1), m.group(2))
                if not found:
                    return self._json({"error": "附件不存在"}, 404)
                apath, aname, amime = found
                with open(apath, "rb") as fh:
                    data = fh.read()
                from urllib.parse import quote
                return self._send(data, amime or "application/octet-stream", extra={
                    "Content-Disposition": "inline; filename*=UTF-8''%s" % quote(aname or "file")})
            if path == "/api/admin/feedback":
                if not admin_ok(self):
                    return self._json({"error": "需要管理员权限"}, 403)
                qs = parse_qs(urlparse(self.path).query)
                status = (qs.get("status") or [""])[0]
                recs = fb.list_all(status or None)
                for r in recs:
                    if r.get("admin_unread"):
                        fb.mark_seen(r["feedback_id"], "admin")
                return self._json({"feedback": recs, "total": len(recs),
                                   "unread": fb.admin_unread_count()})
            if re.fullmatch(r"/api/jobs/[^/]+/feedback", path):
                # 兼容旧调用：改用 /api/support/feedback?job_id=
                m2 = re.fullmatch(r"/api/jobs/([^/]+)/feedback", path)
                u = current_user(self) or {}
                if not u:
                    return self._json({"error": "登录已失效，请重新用钉钉登录"}, 401)
                return self._json({"items": fb.list_for_user(
                    u.get("unionid") or "", m2.group(1))})
            if re.fullmatch(r"/api/auth/wechat/qr/[^/]+/status", path):
                return self._json({"status": "pending", "note": "微信扫码登录未复刻，请用钉钉登录"})
            # ---------------- CAD 出图模块（与气泡标注完全独立）
            m = re.fullmatch(r"/api/cad/jobs/([A-Za-z0-9_-]+)", path)
            if m:
                import cad_jobs
                meta = cad_jobs.get(m.group(1))
                if not meta:
                    return self._json({"error": "任务不存在"}, 404)
                if not cad_jobs.allowed(meta, current_user(self)):
                    return self._json({"error": "无权查看该任务"}, 403)
                return self._json(meta)
            m = re.fullmatch(r"/api/cad/jobs/([A-Za-z0-9_-]+)/(dxf|dwg|preview)", path)
            if m:
                import cad_jobs
                meta = cad_jobs.get(m.group(1))
                if not meta:
                    return self._json({"error": "任务不存在"}, 404)
                if not cad_jobs.allowed(meta, current_user(self)):
                    return self._json({"error": "无权查看该任务"}, 403)
                artifact = m.group(2)
                revision = meta.get("revision", 0)
                if artifact == "preview":
                    fp = cad_jobs.preview_path(m.group(1))
                elif artifact == "dwg":
                    if not meta.get("dwg_available"):
                        return self._json({"error": meta.get("dwg_error") or "DWG 正在生成。"}, 409)
                    fp = cad_jobs.dwg_path(m.group(1), revision)
                else:
                    fp = cad_jobs.dxf_path(m.group(1), revision)
                if not os.path.isfile(fp):
                    return self._json({"error": "图纸还没生成完，请稍候再试。"}, 409)
                try:
                    with open(fp, "rb") as fh:
                        data = fh.read()
                except OSError:
                    return self._json({"error": "图纸文件已清理，请重新上传。"}, 410)
                if artifact == "preview":
                    return self._send(data, "image/png", extra={"Cache-Control": "private, no-store"})
                from urllib.parse import quote
                name = meta.get(artifact + "_name") or "drawing." + artifact
                access_log("cad-" + artifact, self, m.group(1))
                return self._send(
                    data, "application/acad" if artifact == "dwg" else "application/dxf",
                    extra={"Content-Disposition": "attachment; filename*=UTF-8''%s" % quote(name)})
            return self._json({"error": "未实现的接口: " + path}, 404)

        if path == "/api/process" and method == "POST":
            u = current_user(self)
            if not u:
                return self._json({"error": "登录已失效，请重新用钉钉登录"}, 401)
            uid = u.get("unionid") or ""
            if not api_key():
                return self._json({"error": "未配置 DeepSeek API Key，请设置 DEEPSEEK_API_KEY 或 .env.local。"}, 503)
            # 配额放在解析上传之前：否则省下的是这次调用，耗掉的仍是内存与带宽。
            today = daily_job_count(uid)
            if today >= DAILY_JOB_LIMIT:
                return self._json({"error": "今天已提交 %d 次识别，达到每日上限（%d 次），明天再来。"
                                            % (today, DAILY_JOB_LIMIT)}, 429)
            if active_job_count(uid) >= MAX_ACTIVE_JOBS:
                return self._json({"error": "还有识别任务在跑，等它出结果再传下一张。"}, 429)
            raw, filename = parse_upload(body, ctype)
            if raw is None:
                return self._json({"error": "未收到图纸文件，请重新选择图片。"}, 400)
            if len(raw) > MAX_IMAGE_BYTES:
                return self._json({"error": "单张图纸超过 %d MB，请先压缩再上传。"
                                            % (MAX_IMAGE_BYTES // (1024 * 1024))}, 413)
            job_id = "ds-%s-%s" % (time.strftime("%H%M%S"), uuid.uuid4().hex[:6])
            with JOBS_LOCK:
                JOBS.save(job_id, {
                    "job_id": job_id, "status": "running", "progress": 12,
                    "message": "正在调用 DeepSeek 视觉识别…",
                }, user_id=uid, filename=filename)
            threading.Thread(target=run_job, args=(job_id, raw, filename, uid), daemon=True).start()
            access_log("process", self, "%s %s" % (job_id, filename))
            return self._json({"job_id": job_id})

        cad_action = re.fullmatch(r"/api/cad/jobs/([A-Za-z0-9_-]+)/(review|dwg)", path)
        if cad_action and method == "POST":
            import cad_jobs
            user = current_user(self)
            if not user:
                return self._json({"error": "登录已失效，请重新用钉钉登录"}, 401)
            jid, operation = cad_action.groups()
            meta = cad_jobs.get(jid)
            if not meta:
                return self._json({"error": "任务不存在"}, 404)
            if not cad_jobs.allowed(meta, user):
                return self._json({"error": "无权修改该任务"}, 403)
            try:
                if operation == "review":
                    request = json.loads(body)
                    if not isinstance(request, dict):
                        raise ValueError("复核请求格式无效。")
                    cad_jobs.submit_review(jid, request)
                else:
                    cad_jobs.retry_dwg(jid)
            except (UnicodeError, ValueError) as exc:
                return self._json({"error": str(exc)}, 400)
            return self._json({"job_id": jid}, 202)

        if path == "/api/cad/jobs" and method == "POST":
            import cad_jobs
            u = current_user(self)
            if not u:
                return self._json({"error": "登录已失效，请重新用钉钉登录"}, 401)
            raw, filename = parse_upload(body, ctype)
            if raw is None:
                return self._json({"error": "未收到图纸文件，请重新选择 PDF。"}, 400)
            if not filename.lower().endswith(".pdf"):
                return self._json({"error": "CAD 出图只支持 PDF：需要从 PDF 里取矢量几何，"
                                            "图片做不到干净的线。"}, 415)
            if len(raw) > MAX_IMAGE_BYTES:
                return self._json({"error": "单张图纸超过 %d MB，请先压缩再上传。"
                                            % (MAX_IMAGE_BYTES // (1024 * 1024))}, 413)
            # 默认出可编辑图纸；?editable=0 走保真模式（保留原始字形）
            q = parse_qs(urlparse(self.path).query)
            editable = (q.get("editable") or ["1"])[0] not in ("0", "false", "False")
            jid = cad_jobs.create(u.get("unionid") or "", filename, editable=editable)
            threading.Thread(target=cad_jobs.process,
                             args=(jid, raw, filename, prepare_image, prepare_analysis, editable),
                             daemon=True).start()
            access_log("cad-process", self, "%s %s" % (jid, filename))
            return self._json({"job_id": jid})

        if path == "/api/pdf-previews" and method == "POST":
            # 这个接口会真的把 PDF 交给 fitz 解析，不加门就是给人白送 CPU/内存
            if not current_user(self):
                return self._json({"error": "登录已失效，请重新用钉钉登录"}, 401)
            raw, filename = parse_upload(body, ctype)
            if filename and filename.lower().endswith(".pdf"):
                total = 1
                try:
                    import fitz
                    doc = fitz.open(stream=raw, filetype="pdf")
                    total = max(1, doc.page_count)
                    doc.close()
                except Exception:
                    pass
                if total > MAX_PDF_PAGES:
                    return self._json({"error": "PDF 有 %d 页，超过 %d 页上限，请拆分后再传。"
                                                % (total, MAX_PDF_PAGES)}, 413)
                # 只识别第 1 页，统一回报 1 页，避免前端弹出多页选择器却不生效
                return self._json({"page_count": 1, "pages": [{"page": 1}],
                                   "total_pages": total, "note": PDF_ONLY_FIRST})
            return self._json({"page_count": 1, "pages": [{"page": 1}]})

        if path == "/api/auth/dingtalk/login" and method == "POST":
            if not dta.ready():
                return self._json({"error": "尚未配置钉钉应用凭据"}, 503)
            try:
                payload = json.loads(body.decode("utf-8") or "{}")
                info = dta.user_by_code(str(payload.get("code") or "").strip())
                row = dta.identify(info["userid"], info.get("name"))
                sid = dta.create_session(row["id"])
                return self._json({"ok": True, "sid": sid, "user": dta.public_user(row)},
                                  extra=set_sid_cookie(self, sid))
            except PermissionError as exc:
                return self._json({"error": str(exc)}, 403)
            except Exception as exc:
                return self._json({"error": "钉钉免登失败：" + str(exc)}, 502)

        if path == "/api/admin/users" and method == "POST":
            if not admin_ok(self):
                return self._json({"error": "需要管理员权限"}, 403)
            try:
                payload = json.loads(body.decode("utf-8") or "{}")
                userid = str(payload.get("dingtalk_userid") or "").strip()
                if not userid:
                    return self._json({"error": "缺 dingtalk_userid"}, 422)
                row = dta.set_user(userid, str(payload.get("name") or ""),
                                   str(payload.get("role") or ""), payload.get("active"))
                return self._json({"ok": True, "user": dta.public_user(row)})
            except Exception as exc:
                return self._json({"error": str(exc)}, 400)

        if path == "/api/admin/secret" and method == "POST":
            if not admin_ok(self):
                return self._json({"error": "需要管理员权限"}, 403)
            try:
                payload = json.loads(body.decode("utf-8") or "{}")
                key = str(payload.get("key") or "").strip()
                if not key:
                    return self._json({"error": "密钥不能为空"}, 422)
                dta.write_secret(key)
                return self._json({"ok": True, "configured": True})
            except Exception as exc:
                return self._json({"error": str(exc)}, 400)

        if path == "/api/auth/logout" and method == "POST":
            dta.drop_session(sid_from_request(self))
            return self._json({"ok": True}, extra={
                "Set-Cookie": "db_sid=; Path=/; Max-Age=0; SameSite=None"})
        if path == "/api/auth/sample" and method == "POST":
            return self._json({"ok": True, "sample_experience": True})
        if path.startswith("/api/auth/"):
            return self._json({"error": "登录 / 账号服务未启用该接口。"}, 501)

        # ---------------------------------------------------- 图纸关联物料
        m = re.fullmatch(r"/api/jobs/([^/]+)/material", path)
        if m and method == "PUT":
            jid = m.group(1)
            if not self.job_allowed(jid):
                return self._json({"error": "无权修改该任务"}, 403)
            try:
                payload = json.loads(body.decode("utf-8") or "{}")
            except Exception:
                payload = {}
            code = str(payload.get("code") or "").strip()
            with JOBS_LOCK:
                job = JOBS.get(jid)
                if not job:
                    return self._json({"error": "任务不存在"}, 404)
                if code:
                    item = materials.get(code)
                    if not item:
                        return self._json({"error": "物料编码 %s 不在物料库里" % code}, 404)
                    job["material"] = item
                else:
                    job.pop("material", None)
                JOBS.save(jid, job, filename=job.get("original_filename") or "")
            return self._json({"ok": True, "material": job.get("material")})

        # ---------------------------------------------------- 物料表导入
        if path == "/api/materials/import" and method == "POST":
            u = current_user(self) or {}
            if u.get("role") != "admin":
                return self._json({"error": "需要管理员权限"}, 403)
            data, name = parse_upload(body, ctype, "file")
            if not data:
                return self._json({"error": "没有收到 CSV 文件"}, 400)
            try:
                result = materials.import_file(data, source=name or "手动导入")
            except ValueError as exc:
                return self._json({"error": str(exc)}, 400)
            except Exception as exc:
                return self._json({"error": "导入失败：%s" % exc}, 400)
            return self._json(dict(result, filename=name, stats=materials.stats()))

        m = re.fullmatch(r"/api/jobs/([^/]+)/annotations", path)
        if m and method == "PUT":
            if not self.job_allowed(m.group(1)):
                return self._json({"error": "无权修改该任务"}, 403)
            try:
                state = json.loads(body.decode("utf-8") or "{}")
            except Exception:
                state = {}
            with JOBS_LOCK:
                job = JOBS.get(m.group(1))
                if job and job.get("status") == "done":
                    job["annotation_state"] = state
                    if isinstance(state.get("gdt_dimensions"), list):
                        job["gdt_dimensions"] = state["gdt_dimensions"]
                    JOBS.save(m.group(1), job)
            return self._json({"ok": True})

        m = re.fullmatch(r"/api/jobs/([^/]+)", path)
        if m and method == "DELETE":
            if not self.job_allowed(m.group(1)):
                return self._json({"error": "无权删除该任务"}, 403)
            with JOBS_LOCK:
                JOBS.pop(m.group(1), None)
            return self._json({"ok": True})

        # ---------------------------------------------------- 区域重识别
        m = re.fullmatch(r"/api/jobs/([^/]+)/region-ocr", path)
        if m and method == "POST":
            jid = m.group(1)
            u = current_user(self) or {}
            if not u:
                return self._json({"error": "登录已失效，请重新用钉钉登录"}, 401)
            if not self.job_allowed(jid):
                return self._json({"error": "无权操作该任务"}, 403)
            key = api_key()
            if not key:
                return self._json({"error": "未配置识别密钥，请管理员在人员管理页填写。"}, 503)
            with JOBS_LOCK:
                job = JOBS.get(jid)
            if not job:
                return self._json({"error": "任务不存在"}, 404)
            if job.get("status") != "done":
                return self._json({"error": "图纸还在识别中，请稍后再框选。"}, 409)
            try:
                payload = json.loads(body.decode("utf-8") or "{}")
                result = region_ocr(jid, payload.get("bbox") or [], key)
                return self._json(result)
            except ValueError as exc:
                return self._json({"error": str(exc)}, 400)
            except Exception as exc:
                return self._json({"error": "区域识别失败：" + str(exc)}, 502)

        # ---------------------------------------------------- 反馈工单
        m = re.fullmatch(r"/api/jobs/([^/]+)/feedback", path)
        if m and method == "POST":
            u = current_user(self) or {}
            if not u:
                return self._json({"error": "登录已失效，请重新用钉钉登录"}, 401)
            jid = m.group(1)
            if not self.job_allowed(jid):
                return self._json({"error": "无权对该任务提交反馈"}, 403)
            try:
                payload = json.loads(body.decode("utf-8") or "{}")
                rec = fb.create(u.get("unionid") or "", u.get("nickname") or "",
                                jid, payload.get("message"), payload.get("rating"),
                                payload.get("contact") or "")
                return self._json({"ok": True, "feedback": rec})
            except ValueError as exc:
                return self._json({"detail": str(exc), "error": str(exc)}, 422)
            except Exception as exc:
                return self._json({"detail": str(exc)}, 400)

        m = re.fullmatch(r"/api/feedback/([^/]+)/attachment", path)
        if m and method == "POST":
            u = current_user(self) or {}
            if not u:
                return self._json({"error": "登录已失效，请重新用钉钉登录"}, 401)
            rec = fb.get(m.group(1))
            if not rec:
                return self._json({"error": "工单不存在"}, 404)
            if not u.get("is_admin") and rec["user_id"] != (u.get("unionid") or ""):
                return self._json({"error": "无权为该工单上传附件"}, 403)
            raw, filename = parse_upload(body, ctype, field="attachment")
            if raw is None:
                return self._json({"error": "未收到图片，请重新选择截图。"}, 400)
            mime = part_mime(body, ctype, field="attachment")
            try:
                saved = fb.add_attachment(rec["feedback_id"], filename, mime, raw)
                if not saved:
                    return self._json({"error": "工单不存在"}, 404)
                return self._json({"ok": True, "attachment": saved})
            except ValueError as exc:
                return self._json({"error": str(exc)}, 422)

        m = re.fullmatch(r"/api/support/feedback/([^/]+)/messages", path)
        if m and method == "POST":
            u = current_user(self) or {}
            if not u:
                return self._json({"error": "登录已失效，请重新用钉钉登录"}, 401)
            rec = fb.get(m.group(1))
            if not rec:
                return self._json({"error": "工单不存在"}, 404)
            is_admin = bool(u.get("is_admin"))
            if not is_admin and rec["user_id"] != (u.get("unionid") or ""):
                return self._json({"error": "无权回复该工单"}, 403)
            try:
                payload = json.loads(body.decode("utf-8") or "{}")
                role = "admin" if is_admin else "user"
                updated = fb.add_message(rec["feedback_id"], role, payload.get("body"),
                                         u.get("unionid") or "", u.get("nickname") or "")
                if not updated:
                    return self._json({"error": "工单不存在"}, 404)
                return self._json({"ok": True, "feedback": updated})
            except ValueError as exc:
                return self._json({"error": str(exc)}, 422)

        m = re.fullmatch(r"/api/admin/feedback/([^/]+)/messages", path)
        if m and method == "POST":
            if not admin_ok(self):
                return self._json({"error": "需要管理员权限"}, 403)
            u = current_user(self) or {}
            try:
                payload = json.loads(body.decode("utf-8") or "{}")
                updated = fb.add_message(m.group(1), "admin", payload.get("body"),
                                         u.get("unionid") or "", u.get("nickname") or "")
                if not updated:
                    return self._json({"error": "工单不存在"}, 404)
                return self._json({"ok": True, "feedback": updated})
            except ValueError as exc:
                return self._json({"error": str(exc)}, 422)

        m = re.fullmatch(r"/api/admin/feedback/([^/]+)/status", path)
        if m and method == "POST":
            if not admin_ok(self):
                return self._json({"error": "需要管理员权限"}, 403)
            try:
                payload = json.loads(body.decode("utf-8") or "{}")
                updated = fb.set_status(m.group(1), str(payload.get("status") or "").strip())
                if not updated:
                    return self._json({"error": "工单不存在"}, 404)
                return self._json({"ok": True, "feedback": updated})
            except ValueError as exc:
                return self._json({"error": str(exc)}, 422)

        # ---------- 集成内核专用通道（凭 X-Hub-Token，不依赖登录态） ----------
        if path == "/api/hub/sweep" and method == "POST":
            if not hub_token_ok(self):
                return self._json({"error": "需要有效的 X-Hub-Token"}, 403)
            return self._json(hub_sweep("manual"))

        m = re.fullmatch(r"/api/hub/feedback/([^/]+)/status", path)
        if m and method == "POST":
            if not hub_token_ok(self):
                return self._json({"error": "需要有效的 X-Hub-Token"}, 403)
            try:
                payload = json.loads(body.decode("utf-8") or "{}")
                updated = fb.set_status(m.group(1), str(payload.get("status") or "").strip())
                if not updated:
                    return self._json({"error": "工单不存在"}, 404)
                return self._json({"ok": True, "feedback": updated})
            except ValueError as exc:
                return self._json({"error": str(exc)}, 422)

        m = re.fullmatch(r"/api/admin/feedback/([^/]+)", path)
        if m and method == "DELETE":
            if not admin_ok(self):
                return self._json({"error": "需要管理员权限"}, 403)
            if not fb.delete(m.group(1)):
                return self._json({"error": "工单不存在"}, 404)
            return self._json({"ok": True})

        if "/feedback" in path:
            return self._json({"ok": True})
        return self._json({"error": NOTICE}, 501)

    def _placeholder(self, title):
        html = ("<!doctype html><html lang='zh-CN'><meta charset='utf-8'>"
                "<title>%s</title><body style='background:#0b1220;color:#dbe6f5;"
                "font:16px/1.8 \"Microsoft YaHei\",sans-serif;padding:60px;max-width:760px;margin:auto'>"
                "<h1 style='color:#5ac8fa'>%s</h1>"
                "<p>这里是 <b>bubble.biqs.cn/app</b> 的本地一比一界面复刻版。</p>"
                "<p>该页面在本地副本中未包含内容；原站的 %s 页不属于本次复刻范围。</p>"
                "<p style='margin-top:32px'><a href='/app' style='color:#5ac8fa'>← 返回工作台</a></p>"
                "</body></html>") % (title, title, title)
        return self._send(html, "text/html; charset=utf-8")

    def public_base(self):
        c = dta.config()
        if c["public_url"]:
            return c["public_url"].rstrip("/")
        proto = (self.headers.get("X-Forwarded-Proto") or "https").split(",")[0].strip()
        host = (self.headers.get("X-Forwarded-Host") or self.headers.get("Host") or "").split(",")[0].strip()
        return "%s://%s" % (proto, host)

    def _redirect(self, location, extra=None):
        self.send_response(302)
        self.send_header("Location", location)
        self.send_header("Content-Length", "0")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()

    def _oauth(self, which, parsed):
        if not dta.ready():
            return self._send("钉钉应用凭据未配置", "text/plain; charset=utf-8", 503)
        q = parse_qs(parsed.query)
        if which == "start":
            # 把原始 query（含分享码）带在 state 里，回调后原样拼回去
            state = dta.new_state(parsed.query)
            url = dta.oauth_authorize_url(self.public_base() + "/api/auth/dingtalk/oauth/callback", state)
            return self._redirect(url)
        try:
            qs = dta.take_state((q.get("state") or [""])[0])
            info = dta.user_by_oauth_code((q.get("code") or [""])[0])
            row = dta.identify(info["userid"], info.get("name"))
            sid = dta.create_session(row["id"])
        except Exception as exc:
            html = ("<!doctype html><meta charset='utf-8'><title>登录失败</title>"
                    "<body style='font:16px/1.8 \"Microsoft YaHei\",sans-serif;padding:60px;color:#1c2a3a'>"
                    "<h2>钉钉登录失败</h2><p>%s</p>"
                    "<p><a href='/app'>返回重试</a></p></body>") % str(exc).replace("<", "&lt;")
            return self._send(html, "text/html; charset=utf-8", 400)
        target = "/app" + (("?" + qs) if qs else "") + "#_sid=" + sid
        return self._redirect(target, set_sid_cookie(self, sid))

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path
        # 静态根是项目目录，源码 / 凭据 / 数据库一律不准被当静态文件读出去
        if path.startswith("/api/auth/dingtalk/oauth/start"):
            return self._oauth("start", parsed)
        if path.startswith("/api/auth/dingtalk/oauth/callback"):
            return self._oauth("callback", parsed)
        if path.rstrip("/") == "/__hub/sso":
            return self._hub_sso(parsed)
        if path.startswith("/api/"):
            return self._api("GET")
        if path.startswith("/uploads/"):
            return self._serve_upload(parsed)
        if path.rstrip("/") in ("", "/home"):
            # 首页：两个独立入口。气泡标注和 CAD 出图是两条互不相干的流程，
            # 不把 CAD 按钮塞进气泡的标注工具栏里。
            return self._serve_file("home.html", base=ROOT, cache="no-cache")
        if path.rstrip("/") == "/cad":
            return self._serve_file("cad.html", cache="no-cache")
        # 容错：地址栏误带尾随标点（/app. /app, /app。）时也回到工作台。
        # 用精确匹配而不用 startswith，避免 /app.db 这类路径也被当成工作台返回。
        if path in ("/index.html",) or re.fullmatch(r"/app[.,。]?/?", path):
            # 仅用于自测：/app?demo=1 会自动点击「使用示例图纸体验」
            qs_hook = parse_qs(parsed.query)
            if qs_hook.get("demo") == ["1"] or qs_hook.get("library") == ["1"]:
                with open(os.path.join(ROOT, "index.html"), "r", encoding="utf-8") as fh:
                    html = fh.read()
                if qs_hook.get("demo") == ["1"]:
                    hook = ("<script>window.addEventListener('load',function(){"
                            "setTimeout(function(){var b=document.getElementById('idle-sample-button');"
                            "if(b)b.click();},400);});</script>")
                else:
                    # 仅用于自动化截图验收：直接打开历史图纸库
                    hook = ("<script>window.addEventListener('load',function(){"
                            "setTimeout(function(){var b=document.getElementById('header-history-library');"
                            "if(b)b.click();},900);});</script>")
                return self._send(html.replace("</body>", hook + "</body>", 1),
                                  "text/html; charset=utf-8")
            return self._serve_file("index.html", base=ROOT, cache="no-cache")
        if path.rstrip("/") == "/help":
            return self._placeholder("使用帮助")
        if path.rstrip("/") == "/admin":
            return self._placeholder("运营后台")
        if path.rstrip("/") == "/people":
            return self._serve_file("users.html")
        if path.rstrip("/") in ("/admin/feedback", "/feedback-admin"):
            # 页面本身只是壳，数据接口已经要求管理员；但把壳也给匿名用户
            # 等于告诉对方「这里有个后台、它长什么样」，没必要。
            if not admin_ok(self):
                return self._send("forbidden", "text/plain; charset=utf-8", 403)
            return self._serve_file("admin-feedback.html")
        if path.startswith("/static/"):
            # 走自实现的静态出口：不经过 stdlib 的 translate_path，
            # 那条路会先 normpath 把 `/static/../dingtalk.json` 化成 `/dingtalk.json` 再读盘。
            rel = path[len("/static/"):]
            # 带 ?v= 的资源可以缓存：地址里的版本号就是它的身份。
            # 只给 1 天而不是 7 天——万一改了文件忘了 bump 版本号，用户最多晚一天拿到新版本。
            cache = "public, max-age=86400" if parse_qs(parsed.query).get("v") else "no-cache"
            return self._serve_file(rel, cache=cache)
        return self._send("forbidden", "text/plain; charset=utf-8", 403)

    def do_POST(self):
        return self._api("POST")

    def do_PUT(self):
        return self._api("PUT")

    def do_DELETE(self):
        return self._api("DELETE")


if __name__ == "__main__":
    data_dir = dta.init_storage()
    fb.init()
    materials.init()
    ensure_demo_drawing()
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    ds = "已配置 DeepSeek Key（模型 %s）" % DS_MODEL if api_key() else "未配置 DeepSeek Key，识别将不可用"
    mode = ("钉钉登录（人员绑定已启用）" if dta.login_mode() == "dingtalk"
            else "本地演示登录（未配钉钉凭据）")
    print("服务已启动: http://%s:%d/app  ·  %s  ·  %s  ·  数据目录 %s" %
          (HOST, PORT, mode, ds, data_dir), flush=True)
    if HUB_ON:
        # 守护线程：进程退出即随之结束，不需要额外清理。
        threading.Thread(target=hub_loop, name="hub-sweep", daemon=True).start()
        print("  集成内核  %s（每 %d 秒扫描一次工单变更）" % (HUB_URL, HUB_SWEEP_SEC), flush=True)
    else:
        print("  集成内核  未配置（不推事件，其余功能不受影响）", flush=True)
    server.serve_forever()
