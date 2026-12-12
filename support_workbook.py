"""客服台账版式：优先阅读问答，右侧保留取证字段。"""

from datetime import datetime, timedelta, timezone
from collections import defaultdict
from io import BytesIO
import re

from openpyxl import Workbook
from openpyxl.drawing.image import Image as WorkbookImage
from openpyxl.drawing.spreadsheet_drawing import AnchorMarker, OneCellAnchor
from openpyxl.drawing.xdr import XDRPositiveSize2D
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.utils.units import pixels_to_EMU
from PIL import Image


LAYOUT_VERSION = "3"
CHINA = timezone(timedelta(hours=8))
CONTROL = re.compile(r"[\x00-\x08\x0B-\x0C\x0E-\x1F]")
FONT = "Microsoft YaHei UI"
INK, SUBTLE, ACCENT, LINE = "162E28", "476158", "25654F", "D9E4DF"
COLUMNS = ("答复步骤", "状态", "提问人", "玩家问题", "客服答复", "时间", "回答人", "游戏版本", "截图证据", "会话")
WIDTHS = (13, 13, 14, 29, 39, 20, 16, 19, 17, 17)


def paint(cell, *, fill=None, color=INK, size=11, bold=False, horizontal="left", indent=1, valign="center", wrap=False):
    if fill:
        cell.fill = PatternFill("solid", fgColor=fill)
    cell.font = Font(name=FONT, color=color, size=size, bold=bold)
    cell.alignment = Alignment(horizontal=horizontal, vertical=valign, indent=indent, wrap_text=wrap)


def block(sheet, row, start, stop, text, **style):
    for col in range(start, stop + 1):
        paint(sheet.cell(row, col), **style)
    if stop > start:
        sheet.merge_cells(start_row=row, start_column=start, end_row=row, end_column=stop)
    sheet.cell(row, start).value = text


def add_proof(sheet, row, entry, root):
    cell = sheet[f"I{row}"]
    if not entry["evidence"]:
        return
    target = root / entry["evidence"]
    cell.hyperlink = target.absolute().as_uri()
    cell.font = Font(name=FONT, size=10, color=ACCENT, underline="single")
    if sheet.title != "客服问答" or row >= 49 or not target.is_file():
        return
    with Image.open(target) as original:
        preview = original.convert("RGB")
        preview.thumbnail((105, 48), Image.Resampling.LANCZOS)
    data = BytesIO()
    preview.save(data, format="PNG")
    data.seek(0)
    picture = WorkbookImage(data)
    picture.anchor = OneCellAnchor(
        _from=AnchorMarker(col=8, row=row - 1, colOff=pixels_to_EMU(7), rowOff=pixels_to_EMU(5)),
        ext=XDRPositiveSize2D(pixels_to_EMU(preview.width), pixels_to_EMU(preview.height)))
    sheet.add_image(picture)
    cell.alignment = Alignment(vertical="bottom", indent=1)
    sheet.row_dimensions[row].height = max(54, sheet.row_dimensions[row].height)


def organized(rows, chat):
    cases = defaultdict(list)
    for entry in rows:
        cases[entry["case"].split("-", 1)[0]].append(entry)
    steps = 0
    ordered = []
    for case in cases.values():
        chronological = sorted(case, key=lambda entry: (entry["timestamp"], entry["revision"]))
        if chat:
            ordered.extend((step, True, entry) for step, entry in enumerate(chronological, 1))
            continue
        by_revision, posted = {}, []
        for entry in chronological:
            if entry["kind"] == "已观察群回复":
                posted.append(entry)
            else:
                by_revision[entry.get("step_revision") or entry["revision"]] = entry
        numbers = {revision: index for index, revision in enumerate(sorted(by_revision), 1)}
        steps += len(numbers)
        observed = defaultdict(list)
        for entry in posted:
            revision = entry.get("step_revision") or 0
            if not revision:
                # 兼容旧表数据。早期实发记录没有步骤，只在对应草稿文字唯一匹配时归位。
                plain = lambda text: re.sub(r"[\W_]+", "", text or "")
                matches = [key for key, draft in by_revision.items() if draft["timestamp"] <= entry["timestamp"] and
                           plain(draft["answer"]) and plain(draft["answer"]) == plain(entry["answer"])]
                revision = matches[0] if len(matches) == 1 else 0
            observed[numbers.get(revision, 0)].append(entry)
        for revision, number in numbers.items():
            ordered.append((number, True, by_revision[revision]))
            ordered.extend((number, False, entry) for entry in observed[number])
        ordered.extend((0, False, entry) for entry in observed[0])
    return steps, ordered


def format_sheet(sheet, rows, root):
    chat = sheet.title == "内部追问"
    steps, ordered = organized(rows, chat)
    sheet.sheet_view.showGridLines = False
    sheet.sheet_view.zoomScale = 95
    sheet.freeze_panes = "A9"
    sheet.sheet_properties.pageSetUpPr.fitToPage = True
    sheet.page_setup.fitToWidth = 1
    sheet.page_setup.fitToHeight = 0
    sheet.page_setup.orientation = "landscape"
    sheet.sheet_properties.tabColor = "708E84" if chat else "3A8064"
    sheet.print_title_rows = "1:8"
    for column, width in enumerate(WIDTHS, 1):
        sheet.column_dimensions[get_column_letter(column)].width = width

    # 空表也展示实际计数和下一步，不填示例数据。
    block(sheet, 2, 1, 6, "内部追问" if chat else "魔之谷 · 客服问答", size=19, bold=True)
    block(sheet, 2, 7, 10, "北京时间", color=SUBTLE, size=10, horizontal="right")
    block(sheet, 3, 1, 10, "客服与模型的核对记录" if chat else "按问题归档 · 逐步查看客服答复与现场记录", color=SUBTLE, size=10)
    case_ids = {entry["case"].split("-")[0] for entry in rows}
    responded = {entry["case"].split("-")[0] for entry in rows if entry["kind"] == "已观察群回复"}
    if chat:
        stats = ((1, 2, "追问", len(rows)), (3, 4, "关联问题", len(case_ids)),
                 (5, 7, "最近记录", datetime.fromtimestamp(rows[0]["timestamp"], CHINA).strftime("%m-%d %H:%M") if rows else "—"))
    else:
        stats = ((1, 2, "问题", len(case_ids)), (3, 4, "答复步骤", steps),
                 (5, 6, "已观察到回复的问题", len(responded)), (7, 8, "待回告", len(case_ids - responded)))
    for start, stop, label, value in stats:
        block(sheet, 5, start, stop, label, fill="F0F5F2", color=SUBTLE, size=10)
        block(sheet, 6, start, stop, value, fill="F0F5F2", color=ACCENT, size=21, bold=True)
    for row, height in ((1, 10), (2, 34), (3, 22), (4, 8), (5, 18), (6, 33), (7, 12), (8, 28)):
        sheet.row_dimensions[row].height = height
    for column, title in enumerate(COLUMNS, 1):
        title = {1: "追问轮次", 4: "追问", 5: "模型回答"}.get(column, title) if chat else title
        cell = sheet.cell(8, column, title)
        paint(cell, fill="E6EFEB", bold=True)
        cell.border = Border(bottom=Side(style="thin", color="A7C0B3"))
    if not rows:
        for row in range(9, 14):
            for cell in sheet[row][:10]:
                cell.fill = PatternFill("solid", fgColor="F7F9F7")
        block(sheet, 10, 1, 10, "暂无内部追问" if chat else "暂无客服问答", fill="F7F9F7",
              size=14, bold=True, horizontal="center", indent=0)
        block(sheet, 11, 1, 10, "在答复卡里向模型提问后，记录会出现在这里。" if chat else
              "识别到玩家问题并生成答复后，记录和截图会出现在这里。", fill="F7F9F7",
              color=SUBTLE, horizontal="center", indent=0)
        sheet.row_dimensions[10].height = 29
        sheet.row_dimensions[11].height = 24

    for row, (step, primary, entry) in enumerate(ordered, 9):
        headline = primary and step == 1
        local_time = datetime.fromtimestamp(entry["timestamp"], CHINA).replace(tzinfo=None)
        day = f"第 {step} {'轮' if chat else '步'}" if step else "步骤待核对"
        values = (day, entry["kind"], entry["people"], entry["question"], entry["answer"], local_time,
                  entry["writer"], entry["version"], "查看原图" if entry["evidence"] else "—", entry["group"])
        text_height = max(len(entry["answer"]) // 20, len(entry["question"]) // 15, entry["answer"].count("\n"))
        sheet.row_dimensions[row].height = max(56 if headline else 36, min(152, 19 + 15 * text_height))
        for column, value in enumerate(values, 1):
            cell = sheet.cell(row, column)
            if isinstance(value, str):
                # 归档的消息可能以等号开头，始终按文本存储。
                cell.value = CONTROL.sub("", value)[:32767]
                cell.data_type = "s"
            else:
                cell.value = value
            paint(cell, fill="F0F6F2" if headline else "F8FAF9" if row % 2 == 0 else "FFFFFF",
                  color=INK if column in (3, 4, 5) else SUBTLE, bold=column == 4 or column == 1 and headline,
                  size=15 if column == 1 and headline else 12 if column in (4, 5) and headline else 10,
                  valign="center" if column == 1 else "top", wrap=True)
            cell.border = Border(top=Side(style="thin", color="9DBBAB") if headline else None,
                                 bottom=Side(style="hair", color=LINE))
        paint(sheet[f"B{row}"], fill="D9EFE3" if entry["kind"] == "已观察群回复" else "E9EEEC",
              color=ACCENT if entry["kind"] == "已观察群回复" else SUBTLE, size=10, bold=True, wrap=True)
        sheet[f"F{row}"].number_format = "yyyy-mm-dd hh:mm"
        add_proof(sheet, row, entry, root)
    sheet.auto_filter.ref = f"A8:J{max(8, len(ordered) + 8)}"


def write_workbook(path, rows, root):
    book = Workbook()
    book.properties.title = "魔之谷 · 客服问答"
    book.properties.identifier = "vom-support-archive-v" + LAYOUT_VERSION
    first = book.active
    first.title = "客服问答"
    chat = book.create_sheet("内部追问")
    format_sheet(first, [row for row in rows if row["kind"] != "内部追问"], root)
    format_sheet(chat, [row for row in rows if row["kind"] == "内部追问"], root)
    book.save(path)


BUG_COLUMNS = ("编号", "状态", "优先级", "提问人", "玩家问题/现象", "判断依据/可能原因",
               "复现结果", "影响版本", "客服答复", "记录时间", "会话")
BUG_WIDTHS = (15, 12, 9, 14, 30, 40, 27, 19, 38, 18, 17)


def write_bug_workbook(path, bugs):
    """源码问题单独成表，和客服问答分开，便于直接交给技术排期。"""
    book = Workbook()
    book.properties.title = "魔之谷 · 源码问题待修复"
    book.properties.identifier = "vom-support-bugs-v1"
    sheet = book.active
    sheet.title = "待修复列表"
    sheet.sheet_view.showGridLines = False
    sheet.freeze_panes = "A9"
    sheet.sheet_properties.pageSetUpPr.fitToPage = True
    sheet.page_setup.fitToWidth = 1
    sheet.page_setup.fitToHeight = 0
    sheet.page_setup.orientation = "landscape"
    for column, width in enumerate(BUG_WIDTHS, 1):
        sheet.column_dimensions[get_column_letter(column)].width = width
    for row, height in ((1, 10), (2, 34), (3, 22), (4, 8), (5, 18), (6, 33), (7, 12), (8, 28)):
        sheet.row_dimensions[row].height = height
    block(sheet, 2, 1, 7, "魔之谷 · 源码问题待修复", size=19, bold=True)
    block(sheet, 2, 8, 11, "与客服问答分表 · 北京时间", color=SUBTLE, size=10, horizontal="right")
    block(sheet, 3, 1, 11, "仅记录有源码/配置依据的疑似问题；状态由技术确认后更新", color=SUBTLE, size=10)
    high = sum(1 for bug in bugs if bug.get("priority") == "高")
    pending = sum(1 for bug in bugs if str(bug.get("status", "")).startswith("待"))
    stats = ((1, 2, "问题", len(bugs)), (3, 4, "高优先级", high),
             (5, 7, "待确认/待修复", pending), (8, 9, "最近记录",
              datetime.fromtimestamp(bugs[0]["timestamp"], CHINA).strftime("%m-%d %H:%M") if bugs else "—"))
    for start, stop, label, value in stats:
        block(sheet, 5, start, stop, label, fill="F5F1EA", color=SUBTLE, size=10)
        block(sheet, 6, start, stop, value, fill="F5F1EA", color="8A5A2B", size=21, bold=True)
    for column, title in enumerate(BUG_COLUMNS, 1):
        cell = sheet.cell(8, column, title)
        paint(cell, fill="F1E9DE", bold=True)
        cell.border = Border(bottom=Side(style="thin", color="D0B99F"))
    if not bugs:
        block(sheet, 10, 1, 11, "暂无源码问题", fill="FBF8F3", size=14, bold=True,
              horizontal="center", indent=0)
        block(sheet, 11, 1, 11, "模型判断为 investigate 且带源码依据时，会自动进入本表。",
              fill="FBF8F3", color=SUBTLE, horizontal="center", indent=0)
    for row, bug in enumerate(bugs, 9):
        values = (bug.get("case", ""), bug.get("status", "待确认"), bug.get("priority", "中"),
                  bug.get("people", ""), bug.get("question", ""), bug.get("cause", ""),
                  bug.get("reproduction", "未运行"), bug.get("version", ""), bug.get("reply", ""),
                  datetime.fromtimestamp(bug.get("timestamp", 0), CHINA).replace(tzinfo=None),
                  bug.get("group", ""))
        height = max(48, min(180, 20 + 14 * max(len(str(bug.get("cause", ""))) // 30,
                                                  len(str(bug.get("question", ""))) // 24)))
        sheet.row_dimensions[row].height = height
        for column, value in enumerate(values, 1):
            cell = sheet.cell(row, column)
            if isinstance(value, str):
                cell.value = CONTROL.sub("", value)[:32767]
                cell.data_type = "s"
            else:
                cell.value = value
            paint(cell, fill="FFFDF9" if row % 2 else "FFFFFF",
                  color=INK if column in (4, 5, 6, 9) else SUBTLE,
                  bold=column in (1, 2), size=11 if column in (5, 6) else 9,
                  valign="top", wrap=True)
            cell.border = Border(bottom=Side(style="hair", color="E4D8C8"))
        sheet[f"J{row}"].number_format = "yyyy-mm-dd hh:mm"
        paint(sheet[f"B{row}"], fill="FBE3D6" if bug.get("priority") == "高" else "F4EFE6",
              color="A23B2A" if bug.get("priority") == "高" else SUBTLE, bold=True)
    sheet.auto_filter.ref = f"A8:K{max(8, len(bugs) + 8)}"
    book.save(path)
