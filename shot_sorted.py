# -*- coding: utf-8 -*-
"""打开图纸 → 应用气泡排序规则 → 截图，验证编号是否顺着图纸走。

用法：python shot_sorted.py <sid> <port> <out.png>
"""
import sys

from playwright.sync_api import sync_playwright

SID, PORT, OUT = sys.argv[1], sys.argv[2], sys.argv[3]
URL = "http://127.0.0.1:%s/app" % PORT

with sync_playwright() as p:
    browser = p.chromium.launch(channel="msedge", headless=True)
    page = browser.new_context(viewport={"width": 1440, "height": 900}, device_scale_factor=2).new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)[:200]))
    page.goto(URL, wait_until="domcontentloaded")
    page.evaluate("(sid) => localStorage.setItem('drawingBubbleSid', sid)", SID)
    page.goto(URL, wait_until="domcontentloaded")
    page.wait_for_timeout(2500)
    page.locator("#idle-history-button").click()
    page.wait_for_timeout(1600)
    btn = page.get_by_role("button", name="打开图纸", exact=True).first
    if btn.count():
        btn.click()
    page.wait_for_timeout(5000)

    page.locator("#annotation-bubble-sort-rule").click()
    page.wait_for_timeout(1200)
    modal_open = page.evaluate("() => !document.querySelector('#bubble-sort-modal').hidden")
    rules = page.evaluate("""() => [...document.querySelectorAll('#bubble-sort-rule-list li, #bubble-sort-rule-list .bubble-sort-rule')]
        .map((el) => el.innerText.replace(/\\s+/g, ' ').trim()).slice(0, 5)""")
    page.locator("#bubble-sort-apply").click()
    page.wait_for_timeout(2500)

    stat = page.evaluate(r"""
    () => {
      const bubbles = [...document.querySelectorAll(".bubble-callout")].map((el) => {
        const r = el.getBoundingClientRect();
        return {n: Number(el.dataset.bubbleNumber), x: Math.round(r.x + r.width / 2), y: Math.round(r.y + r.height / 2)};
      }).sort((a, b) => a.n - b.n);
      // 相邻编号的"往回跳"次数：下一个编号比上一个小 40px 以上算一次
      let back = 0;
      for (let i = 1; i < bubbles.length; i += 1) {
        if (bubbles[i].y + 40 < bubbles[i - 1].y) back += 1;
      }
      return {count: bubbles.length, backJumps: back, sample: bubbles.slice(0, 10)};
    }
    """)
    page.screenshot(path=OUT)
    browser.close()

print({"modalOpen": modal_open, "rules": rules, "stat": stat, "errors": errors})
