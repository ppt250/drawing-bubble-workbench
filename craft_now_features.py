"""采集现版标注完成后的「功能面」：控件清单、表格列、状态词。"""
import json
import sqlite3
import sys

from playwright.sync_api import sync_playwright

URL = "http://127.0.0.1:8909/app"
VP = {"width": 1440, "height": 900}

CONTROLS = r"""
() => {
  const vis = (el) => {
    if (!el) return false;
    const r = el.getBoundingClientRect();
    const s = getComputedStyle(el);
    return r.width > 1 && r.height > 1 && s.visibility !== 'hidden' && s.display !== 'none';
  };
  const out = [];
  document.querySelectorAll('button, [role="button"], select, input, textarea, a[href]').forEach((el) => {
    if (!vis(el)) return;
    const r = el.getBoundingClientRect();
    if (r.top > 900) return;
    out.push({
      tag: el.tagName.toLowerCase(),
      type: el.getAttribute('type') || '',
      id: el.id || '',
      text: (el.innerText || el.value || '').replace(/\s+/g, ' ').trim().slice(0, 28),
      title: (el.getAttribute('title') || '').slice(0, 28),
      aria: (el.getAttribute('aria-label') || '').slice(0, 28),
      x: Math.round(r.x), y: Math.round(r.y),
    });
  });
  return out;
}
"""


def main():
    conn = sqlite3.connect("fresh-data/app.db")
    sid = conn.execute("select sid from sessions limit 1").fetchone()[0]
    conn.close()

    with sync_playwright() as p:
        browser = p.chromium.launch(channel="msedge", headless=True)
        page = browser.new_context(viewport=VP, device_scale_factor=1).new_page()
        page.goto(URL, wait_until="domcontentloaded")
        page.evaluate("(s) => localStorage.setItem('drawingBubbleSid', s)", sid)
        page.goto(URL, wait_until="networkidle")
        page.wait_for_timeout(2500)
        page.locator("#idle-history-button").click()
        page.wait_for_timeout(1500)
        page.locator("button:has-text('打开图纸')").nth(4).click()
        page.wait_for_timeout(6000)

        controls = page.evaluate(CONTROLS)
        json.dump(controls, open("craft_now_controls.json", "w", encoding="utf-8"),
                  ensure_ascii=False, indent=1)
        print("控件数:", len(controls))

        heads = page.evaluate(
            """() => [...document.querySelectorAll('th, [role="columnheader"]')]
                 .map(e => e.innerText.replace(/\\s+/g,' ').trim()).filter(Boolean)"""
        )
        print("表头:", heads)
        json.dump(heads, open("craft_now_heads.json", "w", encoding="utf-8"), ensure_ascii=False)

        rows = page.evaluate(
            """() => [...document.querySelectorAll('#gdt-table-body tr')]
                 .slice(0, 3).map(t => t.innerText.replace(/\\s+/g,' ').trim())"""
        )
        print("首三行:", rows)

        body = page.evaluate("document.body.innerText")
        for word in ["待复核", "已复核", "已确认", "低置信", "置信", "量具", "分类", "批量", "撤销", "重做"]:
            if word in body:
                print("  含状态词:", word)

        browser.close()


if __name__ == "__main__":
    sys.exit(main())
