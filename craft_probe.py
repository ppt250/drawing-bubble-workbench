"""对原站与现版做结构化对比：取关键元素的计算样式 + 可见文本清单。"""
import json
import sqlite3

from playwright.sync_api import sync_playwright

ORIGIN = "https://bubble.biqs.cn/app"
CURRENT = "http://127.0.0.1:8908/app"
VP = {"width": 1440, "height": 900}

PROBE = r"""
() => {
  const cs = (el) => (el ? getComputedStyle(el) : null);
  const root = getComputedStyle(document.documentElement);
  const body = getComputedStyle(document.body);
  const vars = {};
  for (const sheet of document.styleSheets) {
    let rules;
    try { rules = sheet.cssRules; } catch (e) { continue; }
    if (!rules) continue;
    for (const r of rules) {
      if (r.selectorText === ':root' || (r.selectorText || '').includes(':root')) {
        for (const p of r.style) {
          if (p.startsWith('--')) vars[p] = r.style.getPropertyValue(p).trim();
        }
      }
    }
  }
  const textBlocks = [];
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  while (walker.nextNode()) {
    const t = walker.currentNode.textContent.trim();
    if (!t) continue;
    const el = walker.currentNode.parentElement;
    if (!el) continue;
    const r = el.getBoundingClientRect();
    if (r.width < 2 || r.height < 2) continue;
    const s = getComputedStyle(el);
    if (s.visibility === 'hidden' || s.display === 'none' || Number(s.opacity) < 0.05) continue;
    textBlocks.push({
      text: t.slice(0, 40),
      x: Math.round(r.x), y: Math.round(r.y), w: Math.round(r.width), h: Math.round(r.height),
      size: s.fontSize, weight: s.fontWeight, color: s.color,
    });
  }
  return {
    bodyBg: body.backgroundColor,
    bodyColor: body.color,
    htmlBg: getComputedStyle(document.documentElement).backgroundColor,
    htmlClass: document.documentElement.className,
    htmlTheme: document.documentElement.getAttribute('data-theme'),
    bodyClass: document.body.className,
    themeColorMeta: (document.querySelector('meta[name="theme-color"]') || {}).content || null,
    vars: vars,
    textBlocks,
  };
}
"""


def sid():
    conn = sqlite3.connect(
        r"C:\Users\demo\WorkBuddy\2026-11-09-12-33-22\bubble-replica\e2e-data\app.db"
    )
    row = conn.execute("select sid from sessions limit 1").fetchone()
    conn.close()
    return row[0] if row else ""


def run(page, url, init_sid=None):
    page.goto(url, wait_until="domcontentloaded", timeout=90000)
    if init_sid:
        page.evaluate("(s) => localStorage.setItem('drawingBubbleSid', s)", init_sid)
        page.goto(url, wait_until="networkidle", timeout=90000)
    else:
        page.wait_for_load_state("networkidle", timeout=90000)
    page.wait_for_timeout(3500)
    return page.evaluate(PROBE)


def main():
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="msedge", headless=True)
        page = browser.new_context(viewport=VP, device_scale_factor=1).new_page()
        origin = run(page, ORIGIN)
        now = run(page, CURRENT, init_sid=sid())
        browser.close()

    json.dump(origin, open("craft_origin_probe.json", "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    json.dump(now, open("craft_now_probe.json", "w", encoding="utf-8"), ensure_ascii=False, indent=1)

    for name, d in (("原站", origin), ("现版", now)):
        print(f"===== {name} =====")
        print(" html class :", repr(d["htmlClass"]), "| data-theme:", d["htmlTheme"], "| theme-color:", d["themeColorMeta"])
        print(" body bg    :", d["bodyBg"], "| text:", d["bodyColor"])
        print(" html bg    :", d["htmlBg"], "| 文本块:", len(d["textBlocks"]))
        print(" 关键变量   :", {k: v for k, v in list(d["vars"].items())[:12]})
        print()

    a = {t["text"] for t in origin["textBlocks"]}
    b = {t["text"] for t in now["textBlocks"]}
    only_origin = sorted(a - b)
    only_now = sorted(b - a)
    print("仅原站有 (%d):" % len(only_origin))
    for t in only_origin[:40]:
        print("   -", t)
    print("仅现版有 (%d):" % len(only_now))
    for t in only_now[:40]:
        print("   +", t)


if __name__ == "__main__":
    main()
