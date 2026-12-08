"""在文本块层面量化原站与现版的几何 / 样式漂移。"""
import json

o = json.load(open("craft_origin_probe.json", encoding="utf-8"))
n = json.load(open("craft_now_probe.json", encoding="utf-8"))

oi = {t["text"]: t for t in o["textBlocks"]}
ni = {t["text"]: t for t in n["textBlocks"]}
shared = [k for k in oi if k in ni]

print(f"共有文本块 {len(shared)} / 原站 {len(oi)} / 现版 {len(ni)}\n")

rows = []
for k in shared:
    a, b = oi[k], ni[k]
    dx, dy = b["x"] - a["x"], b["y"] - a["y"]
    dw = b["w"] - a["w"]
    fam = (a["size"] != b["size"]) or (a["weight"] != b["weight"])
    col = a["color"] != b["color"]
    rows.append((abs(dx) + abs(dy) + abs(dw), k, a, b, (dx, dy, dw), fam, col))

rows.sort(reverse=True)

print("位移最大 / 样式变化的元素：")
print(f"{'文本':<22}{'位移(dx,dy)':<18}{'宽度差':<9}{'字号 原→现':<18}{'字色变化'}")
for score, k, a, b, (dx, dy, dw), fam, col in rows:
    if score < 4 and not fam and not col:
        continue
    size = f"{a['size']}→{b['size']}" if fam else "同"
    print(f"{k[:20]:<22}{f'({dx:+d},{dy:+d})':<18}{dw:+d}{'':<6}{size:<18}{'有' if col else '无'}")

moved = [r for r in rows if abs(r[4][0]) + abs(r[4][1]) + abs(r[4][2]) >= 8]
textdiff = [r for r in rows if r[5] or r[6]]
print(f"\n几何位移 ≥8px 的元素：{len(moved)} / {len(shared)}")
print(f"字号/字重或字色变化的元素：{len(textdiff)} / {len(shared)}")

# 文本块整体包围盒（判断整体是否等比）
def bbox(d):
    xs = [t["x"] for t in d["textBlocks"]]
    ys = [t["y"] for t in d["textBlocks"]]
    xe = [t["x"] + t["w"] for t in d["textBlocks"]]
    ye = [t["y"] + t["h"] for t in d["textBlocks"]]
    return min(xs), min(ys), max(xe), max(ye)

print("\n整体文本包围盒  原站:", bbox(o), " 现版:", bbox(n))
