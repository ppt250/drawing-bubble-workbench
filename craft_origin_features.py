"""采集原站示例识别完成后的「功能面」：控件清单、表格列、导出文件。"""
import json
import os
import re
import sys

from playwright.sync_api import sync_playwright

ORIGIN = "https://bubble.biqs.cn/app"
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
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="msedge", headless=True)
        ctx = browser.new_context(viewport=VP, device_scale_factor=1, accept_downloads=True)
        page = ctx.new_page()
        page.goto(ORIGIN, wait_until="networkidle", timeout=90000)
        page.wait_for_timeout(3000)
        page.get_by_text("使用示例图纸体验", exact=False).first.click()

        done = False
        for i in range(72):
            page.wait_for_timeout(5000)
            txt = page.evaluate("document.body.innerText")
            m = re.search(r"总计[:：]\s*(\d+)\s*项", txt)
            n = int(m.group(1)) if m else 0
            if i % 4 == 0:
                print(f"  {i*5:>3}s 标注={n}", flush=True)
            if n > 0:
                print("识别完成，标注", n, flush=True)
                done = True
                break
        if not done:
            print("!! 超时")
            ctx.storage_state(path="craft_origin_state.json")
            browser.close()
            return 1

        page.wait_for_timeout(3000)
        controls = page.evaluate(CONTROLS)
        json.dump(controls, open("craft_origin_controls.json", "w", encoding="utf-8"),
                  ensure_ascii=False, indent=1)
        print("控件数:", len(controls))

        # 表格表头
        heads = page.evaluate(
            """() => [...document.querySelectorAll('th, [role="columnheader"]')]
                 .map(e => e.innerText.replace(/\\s+/g,' ').trim()).filter(Boolean)"""
        )
        print("表头:", heads)
        json.dump(heads, open("craft_origin_heads.json", "w", encoding="utf-8"), ensure_ascii=False)

        # 首行文本（看列内容与「待复核」这类状态）
        rows = page.evaluate(
            """() => [...document.querySelectorAll('#gdt-table-body tr, tbody tr')]
                 .slice(0, 3).map(t => t.innerText.replace(/\\s+/g,' ').trim())"""
        )
        print("首三行:", rows)

        # 页面里出现的状态词
        body = page.evaluate("document.body.innerText")
        for word in ["待复核", "已复核", "已确认", "低置信", "置信", "量具", "分类", "批量", "撤销", "重做"]:
            if word in body:
                print("  含状态词:", word)

        ctx.storage_state(path="craft_origin_state.json")
        print("已保存登录态/会话:", os.path.getsize("craft_origin_state.json"))
        browser.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
