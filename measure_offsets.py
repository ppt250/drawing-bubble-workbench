# -*- coding: utf-8 -*-
"""量气泡中心到它自己标注框中心的距离，找"飘远了"的那几个。

用法：python measure_offsets.py <sid> <port>
"""
import json
import sys

from playwright.sync_api import sync_playwright

SID, PORT = sys.argv[1], sys.argv[2]
URL = "http://127.0.0.1:%s/app" % PORT

with sync_playwright() as p:
    browser = p.chromium.launch(channel="msedge", headless=True)
    page = browser.new_context(viewport={"width": 1440, "height": 900}).new_page()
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

    data = page.evaluate(r"""
    async () => {
      const figure = document.querySelector(".drawing-figure");
      const img = figure.querySelector("img");
      const ir = img.getBoundingClientRect();      const sid = localStorage.getItem("drawingBubbleSid");
      let dims = [];
      try {
        const listRes = await fetch("/api/jobs?limit=5", {headers: {"X-Session-Id": sid}});
        const list = await listRes.json();
        const jobId = (list.jobs || [])[0] && list.jobs[0].job_id;
        const r = await fetch("/api/jobs/" + jobId, {headers: {"X-Session-Id": sid}});
        const j = await r.json();
        dims = (j.annotation_state && j.annotation_state.gdt_dimensions) || j.gdt_dimensions || [];
      } catch (e) { return {error: String(e)}; }
      const scaleX = ir.width / img.naturalWidth;
      const scaleY = ir.height / img.naturalHeight;
      const out = [];
      for (const el of document.querySelectorAll(".bubble-callout")) {
        const n = Number(el.dataset.bubbleNumber);
        const d = dims.find((x) => Number(x.bubble_number) === n);
        if (!d || !d.bbox) continue;
        const b = el.getBoundingClientRect();
        const bx = b.x + b.width / 2, by = b.y + b.height / 2;
        const cx = ir.x + ((d.bbox[0] + d.bbox[2]) / 2) * scaleX;
        const cy = ir.y + ((d.bbox[1] + d.bbox[3]) / 2) * scaleY;
        out.push({n, dist: Math.round(Math.hypot(bx - cx, by - cy)), text: d.text.slice(0, 18), bbox: d.bbox});
      }
      out.sort((a, b) => b.dist - a.dist);
      return {img: [Math.round(ir.width), Math.round(ir.height)], worst: out.slice(0, 14), median: out.length ? out[Math.floor(out.length / 2)].dist : null};
    }
    """)
    browser.close()

print(json.dumps(data, ensure_ascii=False, indent=1))
