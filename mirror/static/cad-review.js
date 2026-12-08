/* PDF measurement selection for the CAD review page. */
window.WorkBuddyCADReview = function (api, submit) {
  "use strict";

  const el = (id) => document.getElementById(id);
  const panel = el("review-panel");
  const editor = el("review-editor");
  const viewer = el("review-viewer");
  const drawing = el("review-drawing");
  const image = el("review-image");
  const overlay = el("review-overlay");
  const queue = new Map();
  let job = null;
  let item = null;
  let box = null;
  let points = [];
  let bases = [];
  let lastBases = null;
  let pick = "";
  let clicks = [];

  function say(text) {
    el("pick-status").textContent = text;
  }

  function selectMode() {
    return el("review-layout").value;
  }

  function calibration() {
    const values = [el("base-first").valueAsNumber, el("base-second").valueAsNumber];
    return bases.length === 4 && values.every((v) => Number.isFinite(v) && v > 0)
      ? values.map((value, index) => ({ value, points: bases.slice(index * 2, index * 2 + 2) }))
      : null;
  }

  function svgNode(tag, attrs) {
    const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
    Object.entries(attrs).forEach(([k, v]) => node.setAttribute(k, v));
    overlay.appendChild(node);
  }

  function redraw() {
    if (!job || !job.report.source_page) return;
    const { width, height } = job.report.source_page;
    overlay.setAttribute("viewBox", "0 0 " + width + " " + height);
    overlay.replaceChildren();
    if (box) {
      const x0 = Math.min(box[0], box[2]);
      const y0 = Math.min(box[1], box[3]);
      const w = Math.abs(box[2] - box[0]);
      const h = Math.abs(box[3] - box[1]);
      if (w && h) {
        svgNode("rect", { x: x0, y: y0, width: w, height: h,
          fill: "#2f6fed30", stroke: "#2f6fed", "stroke-width": 1 });
      } else {
        svgNode("circle", { cx: x0, cy: y0, r: 4, fill: "none", stroke: "#2f6fed" });
      }
    }
    [[points, "#107c41"], [bases, "#9b5314"], [clicks, "#e8493a"]].forEach(([nodes, color]) => {
      nodes.forEach(([x, y], i) => {
        svgNode("circle", { cx: x, cy: y, r: 2.6, fill: color, stroke: "#fff", "stroke-width": .7 });
        const label = document.createElementNS(overlay.namespaceURI, "text");
        label.setAttribute("x", x + 3.5);
        label.setAttribute("y", y - 3);
        label.setAttribute("font-size", 7);
        label.setAttribute("fill", color);
        label.textContent = i + 1;
        overlay.appendChild(label);
      });
    });
  }

  function focusBox() {
    if (!box || !job || editor.classList.contains("hidden")) return;
    const { width, height } = job.report.source_page;
    viewer.scrollLeft = drawing.clientWidth * (box[0] + box[2]) / (2 * width) - viewer.clientWidth / 2;
    viewer.scrollTop = drawing.clientHeight * (box[1] + box[3]) / (2 * height) - viewer.clientHeight / 2;
  }

  function zoom() {
    drawing.style.width = Number(el("review-zoom").value) * 100 + "%";
    requestAnimationFrame(focusBox);
  }

  function stopPicking() {
    pick = "";
    clicks = [];
    drawing.classList.remove("picking");
  }

  function open(row) {
    if (!job) return;
    item = row;
    const existing = queue.get(row.id);
    const geometry = row.geometry || {};
    box = existing?.box || row.bbox_pt || null;
    points = existing?.points || [];
    bases = existing?.calibration?.flatMap((anchor) => anchor.points) || [];
    el("base-first").value = existing?.calibration?.[0]?.value || "";
    el("base-second").value = existing?.calibration?.[1]?.value || "";
    el("review-text").value = existing?.text || (row.text === "源图尺寸" ? "" : row.text || "");
    el("review-heading").textContent = row.text ? "复核 " + row.text : "添加漏标尺寸";
    const layout = el("review-layout");
    layout.options[0].disabled = !row.geometry;
    layout.value = existing?.layout || (row.geometry ? "source"
      : /°/.test(row.text || "") ? "angular" : /^(?:[Ø⌀ΦφR])/i.test(row.text || "") ? "radial" : "horizontal");
    el("queue-note").disabled = row.id.startsWith("new-");
    el("use-bases").disabled = !lastBases;
    stopPicking();
    editor.classList.remove("hidden");
    const url = api("/api/cad/jobs/" + job.job_id + "/preview");
    if (image.getAttribute("src") !== url) image.src = url;
    say(geometry.calibrated ? "已有同视图比例。请核对图上数字、公差和测量方式。"
      : "按原图录入尺寸。尺寸的文字范围不准确时，先重新框选。");
    zoom();
    redraw();
    editor.scrollIntoView({ block: "nearest" });
  }

  function begin(kind) {
    if (!item) return;
    if (kind === "points" && selectMode() === "source") {
      say("已采用原图识别的测量点。需要重选时，请切换测量方式。");
      return;
    }
    pick = kind;
    clicks = [];
    drawing.classList.add("picking");
    say(kind === "box" ? "点选原尺寸文字框的两个对角。"
      : kind === "bases" ? "依次点选第一段和第二段已知尺寸的两端，再填写两段的标称长度。"
      : selectMode() === "angular" ? "依次点选角度顶点、第一条边和第二条边上的点。"
      : selectMode() === "radial" ? "依次点选真实圆心和圆边。"
      : "点选原图中该尺寸的两个测量点。");
    redraw();
  }

  image.addEventListener("load", () => { redraw(); focusBox(); });
  image.addEventListener("error", () => say("原图预览加载失败。请重新生成该图纸。"));
  drawing.addEventListener("click", (event) => {
    if (!pick || !image.naturalWidth) return;
    const dimensions = job.report.source_page;
    const rect = image.getBoundingClientRect();
    const x = (event.clientX - rect.left) / rect.width * dimensions.width;
    const y = (event.clientY - rect.top) / rect.height * dimensions.height;
    if (x < 0 || x > dimensions.width || y < 0 || y > dimensions.height) return;
    clicks.push([Number(x.toFixed(3)), Number(y.toFixed(3))]);
    const count = pick === "bases" ? 4 : pick === "points" && selectMode() === "angular" ? 3 : 2;
    if (clicks.length === count) {
      if (pick === "box") box = [...clicks[0], ...clicks[1]];
      if (pick === "points") points = clicks;
      if (pick === "bases") bases = clicks;
      say(pick === "bases" ? "已选取两个比例基准，请填写标称长度。" : "已选点。");
      stopPicking();
    }
    redraw();
  });

  el("pick-box").onclick = () => begin("box");
  el("pick-points").onclick = () => begin("points");
  el("pick-bases").onclick = () => begin("bases");
  el("review-zoom").oninput = zoom;
  el("review-layout").onchange = () => { stopPicking(); points = []; redraw(); };
  el("close-editor").onclick = () => { stopPicking(); editor.classList.add("hidden"); };
  el("add-missing").onclick = () => open({
    id: "new-" + Date.now().toString(36) + "-" + Math.random().toString(36).slice(2, 8), text: ""
  });
  el("use-bases").onclick = () => {
    if (!lastBases) return;
    bases = lastBases.flatMap((anchor) => anchor.points);
    el("base-first").value = lastBases[0].value;
    el("base-second").value = lastBases[1].value;
    redraw();
    say("已沿用刚才的基准。请核对它们和当前尺寸位于同一视图。");
  };

  function renderQueue() {
    const list = el("review-queue");
    list.replaceChildren();
    queue.forEach((decision, id) => {
      const li = document.createElement("li");
      li.textContent = (decision.text || "源图尺寸") + " · " +
        (decision.action === "dimension" ? "重建尺寸 " : "保留原文 ");
      const remove = document.createElement("button");
      remove.type = "button";
      remove.className = "secondary";
      remove.textContent = "移除";
      remove.onclick = () => { queue.delete(id); renderQueue(); };
      li.appendChild(remove);
      list.appendChild(li);
    });
    list.classList.toggle("hidden", !queue.size);
    el("queued-count").textContent = queue.size ? "已加入 " + queue.size + " 项" : "";
  }

  el("queue-dimension").onclick = () => {
    if (!item) return;
    const text = el("review-text").value.trim();
    const layout = selectMode();
    const validBox = box && box[0] !== box[2] && box[1] !== box[3];
    if (!text || !validBox) return say("请填写图上尺寸，并框选原尺寸文字。");
    if (layout !== "source" && points.length !== (layout === "angular" ? 3 : 2)) {
      return say("请先在原图上选择足够的测量点。");
    }
    const anchors = calibration();
    const angular = layout === "angular" || layout === "source" && item.geometry?.kind === "angular";
    if (!angular && !anchors && !(layout === "source" && item.geometry?.calibrated)) {
      return say("请选择两个比例基准，并填写标称长度。");
    }
    if (anchors) lastBases = anchors;
    queue.set(item.id, { id: item.id, action: "dimension", text, layout, points, box, calibration: anchors });
    renderQueue();
    editor.classList.add("hidden");
  };
  el("queue-note").onclick = () => {
    if (!item || item.id.startsWith("new-")) return;
    queue.set(item.id, { id: item.id, action: "note", text: item.text });
    renderQueue();
    editor.classList.add("hidden");
  };
  el("submit-review").onclick = () => {
    const coverage = el("coverage").checked;
    if (!job || (!queue.size && !coverage)) return;
    submit(job, "review", {
      revision: job.revision || 0, items: Array.from(queue.values()), coverage_confirmed: coverage
    });
  };

  return {
    open: open,
    render: function (active) {
      const sameJob = job && job.job_id === active.job_id;
      if (!sameJob || job.revision !== active.revision) {
        if (!sameJob) lastBases = null;
        queue.clear();
        editor.classList.add("hidden");
      }
      job = active;
      const canReview = Boolean(job.editable && job.report?.source_page);
      panel.classList.toggle("hidden", !canReview);
      el("coverage").checked = Boolean(job.report?.coverage_confirmed);
      renderQueue();
    }
  };
};
