"""量化原站与现版的气泡视觉参数：直径、数量、绿色框样式。

只统计「图纸画布」区域，避开左侧表格与工具栏。
"""
import cv2
import numpy as np


def analyze(path, roi, label):
    img = cv2.imread(path)
    x1, y1, x2, y2 = roi
    crop = img[y1:y2, x1:x2]
    hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
    b, g, r = crop[:, :, 0].astype(int), crop[:, :, 1].astype(int), crop[:, :, 2].astype(int)

    # 红色气泡：R 高、G/B 低
    red = ((r > 130) & (g < 95) & (b < 95)).astype(np.uint8) * 255
    red = cv2.morphologyEx(red, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
    n, lab, stats, cent = cv2.connectedComponentsWithStats(red, 8)
    sizes, boxes = [], []
    for i in range(1, n):
        x, y, w, h, area = stats[i]
        if area < 45 or w < 5 or h < 5:
            continue
        if w > 60 or h > 60:      # 去掉大面积红色（表格待复核标签等）
            continue
        if not (0.55 <= w / h <= 1.8):
            continue
        sizes.append((w + h) / 2)
        boxes.append((x + w / 2, y + h / 2, w, h))

    # 绿色高亮框：G 明显高于 R 和 B
    green = ((g > 120) & (g - r > 45) & (g - b > 15)).astype(np.uint8) * 255
    green_px = int((green > 0).sum())

    print(f"===== {label} =====")
    if sizes:
        s = np.array(sizes)
        print(f" 气泡数(测到) {len(sizes)}   直径 中位 {np.median(s):.1f}px  "
              f"均值 {s.mean():.1f}  P10 {np.percentile(s,10):.1f}  P90 {np.percentile(s,90):.1f}")
    else:
        print(" 未测到气泡")
    print(f" 绿色像素 {green_px}   画布 {x2-x1}x{y2-y1}")
    return sizes, boxes, green_px


# ROI 取图纸画布：两侧避开表格/工具栏
ORIGIN = ("craft_origin_result.png", (380, 155, 1434, 888))
NOW = ("craft_now_result.png", (380, 155, 1434, 888))

a = analyze(ORIGIN[0], ORIGIN[1], "原站 示例图纸")
b = analyze(NOW[0], NOW[1], "现版 real_drawing")

if a[0] and b[0]:
    print("\n气泡直径比（现版 / 原站）: %.2f" % (np.median(b[0]) / np.median(a[0])))
    print("绿色高亮像素比（现版 / 原站）: %.2f" % (b[2] / max(1, a[2])))
