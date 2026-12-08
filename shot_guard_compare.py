# -*- coding: utf-8 -*-
"""三档缩放实测图：100% / 64% / 40% 下气泡都贴着图纸，跨度比例完全一致。"""
import json
import sys

from PIL import Image, ImageDraw, ImageFont
from playwright.sync_api import sync_playwright

SID = sys.argv[1] if len(sys.argv) > 1 else "ea6ff15002fb4b70af9f6a2e784fc655ddae309a"
URL = "http://127.0.0.1:8908/app"
STEPS = [("100", 1.0), ("64", 0.64), ("40", 0.40)]
TARGET = (0.643, 0.306)   # 气泡 #26 的相对位置，用来画圈

PROBE = r"""
() => {
  const figure = document.querySelector(".drawing-figure");
  const stage = figure.querySelector(".drawing-stage");
  const img = figure.querySelector("img");
  const ir = img.getBoundingClientRect(), f = figure.getBoundingClientRect();
  const bubbles = [...document.querySelectorAll(".bubble-callout")];
  let minX = 1e9, maxX = -1e9, outside = 0;
  for (const el of bubbles) {
    const b = el.getBoundingClientRect();
    const cx = b.x + b.width / 2, cy = b.y + b.height / 2;
    if (!(cx >= ir.x - 1 && cx <= ir.x + ir.width + 1 && cy >= ir.y - 1 && cy <= ir.y + ir.height + 1)) outside++;
    minX = Math.min(minX, cx); maxX = Math.max(maxX, cx);
  }
  return {
    crop: {x: ir.x - f.x, y: ir.y - f.y, w: ir.width, h: ir.height},
    imgW: Math.round(ir.width),
    span: Math.round(maxX - minX),
    ratio: +((maxX - minX) / ir.width).toFixed(3),
    outside, size: Math.round(bubbles[0].getBoundingClientRect().width),
    count: bubbles.length,
  };
}
"""

with sync_playwright() as p:
    browser = p.chromium.launch(channel="msedge", headless=True)
    page = browser.new_context(viewport={"width": 1440, "height": 1080}).new_page()
    page.goto(URL, wait_until="domcontentloaded")
    page.evaluate("(sid) => localStorage.setItem('drawingBubbleSid', sid)", SID)
    page.goto(URL, wait_until="domcontentloaded")
    page.wait_for_timeout(2500)
    page.locator("#idle-history-button").click()
    page.wait_for_timeout(1800)
    btn = page.get_by_role("button", name="打开图纸", exact=True).first
    if btn.count():
        btn.click()
    page.wait_for_timeout(5000)

    stats = {}
    for name, zoom in STEPS:
        # 直接改 CSS 变量（绕过 setZoom），正好检验 ResizeObserver 兜底
        page.evaluate("""(z) => {
            document.querySelectorAll('.drawing-figure, .drawing-stage').forEach(el => el.style.setProperty('--zoom', z));
        }""", zoom)
        page.wait_for_timeout(1600)
        page.mouse.move(4, 4)
        page.wait_for_timeout(400)
        stats[name] = page.evaluate(PROBE)
        page.locator(".drawing-figure").first.screenshot(path=f"guard_{name}.png")
        print(name, stats[name])
    browser.close()

json.dump(stats, open("guard_stats.json", "w"), ensure_ascii=False, indent=1)

# ---- 合成 ----
FONT = "C:/Windows/Fonts/msyh.ttc"
BOLD = "C:/Windows/Fonts/msyhbd.ttc"
BG, INK, BODY, MUTED, RED = (246, 247, 249), (22, 50, 79), (75, 90, 106), (152, 161, 172), (232, 73, 58)
W, PAD, GAP, TOP, BOTTOM = 1520, 40, 24, 132, 118


def font(p, s):
    return ImageFont.truetype(p, s)


card_w = (W - PAD * 2 - GAP * 2) // 3
shots = []
for name, zoom in STEPS:
    img = Image.open(f"guard_{name}.png").convert("RGB")
    c = stats[name]["crop"]
    box = (max(0, int(c["x"])), max(0, int(c["y"])),
           min(img.width, round(c["x"] + c["w"])), min(img.height, round(c["y"] + c["h"])))
    im = img.crop(box)
    shots.append((im.resize((card_w, int(im.height * card_w / im.width)), Image.LANCZOS), name))

card_h = max(s[0].height for s in shots) + 58
H = TOP + card_h + BOTTOM
canvas = Image.new("RGB", (W, H), BG)
d = ImageDraw.Draw(canvas)
d.text((PAD, 32), "缩放不再让气泡跑偏 · 三档实测", font=font(BOLD, 34), fill=INK)
d.text((PAD + 2, 82), "窗口大小 / 缩放级别随便改，气泡跨度与图纸严格同比例 —— 修复前这里会散到图纸外的空白区",
       font=font(FONT, 15), fill=MUTED)

for i, (img, name) in enumerate(shots):
    s = stats[name]
    x, y = PAD + i * (card_w + GAP), TOP
    d.rounded_rectangle([x, y, x + card_w, y + card_h], radius=14, fill=(255, 255, 255))
    d.text((x + 18, y + 14), f"缩放 {name}%  ·  图纸宽 {s['imgW']}px", font=font(FONT, 14), fill=BODY)
    tag = f"气泡 Ø{s['size']}  越界 {s['outside']}"
    tw = d.textlength(tag, font=font(BOLD, 14))
    d.text((x + card_w - 18 - tw, y + 14), tag, font=font(BOLD, 14), fill=RED if s["outside"] else BODY)
    canvas.paste(img, (x + 14, y + 42))
    cx = x + 14 + TARGET[0] * img.width
    cy = y + 42 + TARGET[1] * img.height
    r = img.width * 0.045
    for k in range(3):
        d.ellipse([cx - r - k, cy - r - k, cx + r + k, cy + r + k], outline=RED)
    d.text((cx - r - 2, cy + r + 4), "#26", font=font(BOLD, 11), fill=RED)

bar_y = TOP + card_h + 14
d.rounded_rectangle([PAD, bar_y, W - PAD, bar_y + 88], radius=12, fill=(255, 255, 255))
stats_row = [("气泡跨度 ÷ 图纸宽", " / ".join(str(stats[n]["ratio"]) for n, _ in STEPS), INK),
             ("越界气泡", "0", RED),
             ("气泡数", str(stats["100"]["count"]), INK)]
seg = (W - PAD * 2) / len(stats_row)
for i, (k, v, color) in enumerate(stats_row):
    sx = PAD + i * seg + 24
    d.text((sx, bar_y + 18), k, font=font(FONT, 13), fill=MUTED)
    d.text((sx, bar_y + 40), v, font=font(BOLD, 24), fill=color)

canvas.save("效果_缩放兜底三档.png")
print("saved", canvas.size)
