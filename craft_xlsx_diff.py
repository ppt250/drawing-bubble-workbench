"""对比原站与现版导出 Excel 的列结构。"""
import openpyxl


def dump(path, label):
    wb = openpyxl.load_workbook(path)
    print(f"===== {label} =====")
    print(" 工作表:", wb.sheetnames)
    ws = wb.worksheets[0]
    print(f" 主表 {ws.title}: {ws.max_row} 行 x {ws.max_column} 列, 冻结 {ws.freeze_panes}")
    print(" 合并区域数:", len(ws.merged_cells.ranges))
    for i, row in enumerate(ws.iter_rows(min_row=1, max_row=min(ws.max_row, 10), values_only=True), 1):
        cells = [("" if v is None else str(v).replace("\n", "/"))[:16] for v in row]
        # 去掉尾部空列，避免刷屏
        while cells and cells[-1] == "":
            cells.pop()
        print(f"  R{i}: " + " | ".join(cells))
    return wb


a = dump("export_origin.xlsx", "原站")
b = dump("export_now.xlsx", "现版")

print("\n===== 表头对比 =====")
ah = [c.value for c in a.worksheets[0][7]]
bh = [c.value for c in b.worksheets[0][7]]
ah = [str(v).split("\n")[0] if v else "" for v in ah]
bh = [str(v).split("\n")[0] if v else "" for v in bh]
print("原站第 8 行表头:", ah)
print("现版第 8 行表头:", bh)
print("仅原站有:", [h for h in ah if h and h not in bh])
print("仅现版有:", [h for h in bh if h and h not in ah])
