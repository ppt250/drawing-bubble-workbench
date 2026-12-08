"""合成「原站 vs 现版」深度复刻比对图。"""
from PIL import Image, ImageDraw, ImageFont

W = 1520
PAD = 40
GAP = 24
COL = (W - PAD * 2 - GAP) // 2
BG = "#f6f7f9"
INK = "#16324f"
MUTED = "#6b7785"
LINE = "#e6e9ee"
RED = "#e8493a"
BLUE = "#2f6fed"


def font(size, bold=False):
    size = int(size)
    for name in (
        ("msyhbd.ttc" if bold else "msyh.ttc"),
        ("msyh.ttf"),
        ("simhei.ttf"),
    ):
        try:
            return ImageFont.truetype(f"C:/Windows/Fonts/{name}", size)
        except Exception:
            continue
    return ImageFont.load_default()


def fit(img, w):
    h = round(img.height * w / img.width)
    return img.resize((w, h), Image.LANCZOS)


def panel(img, caption, tag):
    """一张图 + 上方标签 + 下方说明，返回 (图, 高度)。"""
    im = fit(img, COL)
    d = ImageDraw.Draw(im)
    # 标签胶囊
    f = font(13, True)
    tw = d.textlength(tag, font=f)
    d.rounded_rectangle([10, 10, 10 + tw + 22, 34], radius=12, fill=(255, 255, 255))
    d.text((21, 14), tag, font=f, fill=INK)
    return im, caption


rows = []

frame = Image.new("RGB", (W, 10), BG)
d = ImageDraw.Draw(frame)

# ---------- 头部 ----------
header_h = 118
top = Image.new("RGB", (W, header_h), BG)
dt = ImageDraw.Draw(top)
dt.text((PAD, 26), "原站 vs 现版 · 深度复刻比对", font=font(34, True), fill=INK)
dt.text(
    (PAD, 74),
    "同为 1440×900 视口 · 原站匿名访问、现版已登录（同一状态才可比）",
    font=font(14),
    fill=MUTED,
)
rows.append(top)

# ---------- 行 1：首页 ----------
o1 = Image.open("craft_origin_view.png").convert("RGB")
n1 = Image.open("craft_now_view.png").convert("RGB")
a1, _ = panel(o1, "原站 bubble.biqs.cn/app", "原站")
b1, _ = panel(n1, "现版 127.0.0.1:8908/app", "现版")
rows.append(("pair", a1, b1, "首页 · 布局几何完全一致（57 个共有文本块，位移 ≤1px）；背景由深色翻成浅色"))

# ---------- 行 2：结果页 ----------
o2 = Image.open("craft_origin_result.png").convert("RGB")
n2 = Image.open("craft_now_result.png").convert("RGB")
a2, _ = panel(o2, "原站示例图纸 · 59 项标注", "原站")
b2, _ = panel(n2, "现版 real_drawing · 75 项标注", "现版")
rows.append(("pair", a2, b2, "标注结果页 · 气泡默认同为水滴状；现版每颗都加了红色虚线箭头引线，原站没有"))

# ---------- 底部：差异清单 ----------
notes = [
    ("主题", "深色 #05080f → 浅色 #f5f5f7，由 apple-theme.css 一层覆盖，停用引用即可回滚", RED),
    ("气泡", "形状一致（水滴状+尖尾），但现版 75/75 全部额外画了虚线箭头引线", RED),
    ("登录", "原站可匿名浏览工作台；现版匿名直接弹钉钉登录墙", BLUE),
    ("识别方案", "原站 Qwen3-VL-30B-A3B-Instruct；现版 DeepSeek-OCR / DeepSeek-OCR 2", BLUE),
    ("新增功能", "现版多了「图纸物料」三字段（原站无），属功能增量不是走样", "#2fa55f"),
]

note_h = 40 + len(notes) * 30
bottom = Image.new("RGB", (W, note_h), BG)
db = ImageDraw.Draw(bottom)
db.text((PAD, 12), "差异清单", font=font(17, True), fill=INK)
y = 48
for tag, text, color in notes:
    db.ellipse([PAD + 2, y + 7, PAD + 10, y + 15], fill=color)
    db.text((PAD + 22, y), tag, font=font(14, True), fill=INK)
    db.text((PAD + 108, y), text, font=font(13.5), fill=MUTED)
    y += 30
rows.append(bottom)

# ---------- 拼装 ----------
pair_h = None
total_h = 0
for item in rows:
    if isinstance(item, Image.Image):
        total_h += item.height
    else:
        total_h += item[1].height + 30

canvas = Image.new("RGB", (W, total_h), BG)
d = ImageDraw.Draw(canvas)
y = 0
for item in rows:
    if isinstance(item, Image.Image):
        canvas.paste(item, (0, y))
        y += item.height
    else:
        _, a, b, cap = item
        canvas.paste(a, (PAD, y))
        canvas.paste(b, (PAD + COL + GAP, y))
        # 细边框
        d.rectangle([PAD, y, PAD + COL, y + a.height], outline=LINE, width=1)
        d.rectangle([PAD + COL + GAP, y, PAD + COL * 2 + GAP, y + b.height], outline=LINE, width=1)
        d.text((PAD, y + a.height + 8), cap, font=font(13), fill=MUTED)
        y += a.height + 30

canvas.save("复刻比对_原站vs现版_20261113.png")
print("saved", canvas.size)
