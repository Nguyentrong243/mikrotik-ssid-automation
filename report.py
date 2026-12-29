"""Xuất báo cáo Excel: trạng thái AP, ma trận SSID, lịch sử thay đổi, lịch bật/tắt."""
import io
from datetime import datetime

import scheduler

TEAL, NAVY = "0B7F72", "0F1B2D"
OK_FILL, WARN_FILL, BAD_FILL, GREY_FILL = "DDF5EF", "FFF0D1", "FBE1E1", "E8EBEF"
ACTION_TEXT = {"create": "tạo", "update": "cập nhật", "delete": "xóa", "repair": "sửa dở dang",
               "enable": "bật", "disable": "tắt", "connect": "kết nối"}
STATUS_TEXT = {"ok": "thành công", "skipped": "bỏ qua", "rollback": "lỗi + rollback", "error": "lỗi kết nối"}


def consistency(matrix, devices, name):
    """(đồng nhất?, mô tả) của một SSID giữa các AP đang online."""
    vals = [matrix.get(name, {}).get(d["name"]) for d in devices if d["online"]]
    if not vals:
        return False, "Không có AP online"
    if any(v and v["partial"] for v in vals):
        return False, "Có AP bị dở dang"
    if any(not v for v in vals):
        return False, "Thiếu trên một số AP"
    f = vals[0]
    if any(v["vlan"] != f["vlan"] or v["sec"] != f["sec"] or v.get("enabled", True) != f.get("enabled", True) for v in vals):
        return False, "Khác nhau giữa các AP"
    return True, "Đồng nhất" + ("" if f.get("enabled", True) else " (đang tắt)")


def cell_text(entry, dev):
    if not dev["online"]:
        return "offline", GREY_FILL
    if not entry:
        return "—", None
    if entry["partial"]:
        return f"dở dang · VLAN {entry['vlan']}", WARN_FILL
    if not entry.get("enabled", True):
        return f"TẮT · VLAN {entry['vlan']} · {entry['sec']}", GREY_FILL
    return f"VLAN {entry['vlan']} · {entry['sec']}", OK_FILL


def build_xlsx(state, history, rules, mode, trunk):
    """state: kết quả của collect_state() trong webapp. Không bao giờ ghi mật khẩu vào báo cáo."""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    head_font, head_fill = Font(bold=True, color="FFFFFF"), PatternFill("solid", fgColor=TEAL)

    def fill(c):
        return PatternFill("solid", fgColor=c)

    def header(ws, row, titles):
        for i, t in enumerate(titles, 1):
            c = ws.cell(row=row, column=i, value=t)
            c.font, c.fill = head_font, head_fill
            c.alignment = Alignment(vertical="center")

    def widths(ws, ws_widths):
        for i, w in enumerate(ws_widths, 1):
            ws.column_dimensions[get_column_letter(i)].width = w

    devices, matrix = state["devices"], state["matrix"]
    names = sorted(set(matrix) | {n for n, d in state["desired"].items() if d["action"] != "delete"})
    cons = {n: consistency(matrix, devices, n) for n in names}

    wb = Workbook()
    # --- Tổng quan
    ws = wb.active
    ws.title = "Tổng quan"
    ws["A1"] = "BÁO CÁO TRẠNG THÁI SSID"
    ws["A1"].font = Font(bold=True, size=16, color=NAVY)
    rows = [
        ("Thời điểm lập báo cáo", datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
        ("Chế độ", "Mô phỏng (VLAN + bridge)" if mode == "simulate" else "Wireless thật"),
        ("Cổng trunk", trunk),
        ("Số AP quản lý", len(devices)),
        ("Số AP đang online", sum(1 for d in devices if d["online"])),
        ("Số SSID", len(names)),
        ("SSID đồng nhất giữa các AP", sum(1 for n in names if cons[n][0])),
        ("SSID cần xử lý (lệch / thiếu / dở dang)", sum(1 for n in names if not cons[n][0])),
        ("Số lần thay đổi trong lịch sử (thành công)", sum(1 for h in history if h["status"] == "ok")),
        ("Số lần lỗi có rollback trong lịch sử", sum(1 for h in history if h["status"] == "rollback")),
        ("Số lịch bật/tắt đang hoạt động", sum(1 for r in rules if r.get("active", True))),
    ]
    for i, (k, v) in enumerate(rows, 3):
        ws.cell(row=i, column=1, value=k).font = Font(bold=True)
        ws.cell(row=i, column=2, value=v).alignment = Alignment(horizontal="left")
    widths(ws, [46, 34])

    # --- Ma trận SSID
    ws = wb.create_sheet("Ma trận SSID")
    header(ws, 1, ["SSID"] + [d["name"] for d in devices] + ["Trạng thái"])
    for r, n in enumerate(names, 2):
        ws.cell(row=r, column=1, value=n).font = Font(bold=True)
        for c, d in enumerate(devices, 2):
            text, color = cell_text(matrix.get(n, {}).get(d["name"]), d)
            cell = ws.cell(row=r, column=c, value=text)
            if color:
                cell.fill = fill(color)
        ok, text = cons[n]
        cell = ws.cell(row=r, column=len(devices) + 2, value=text)
        cell.fill = fill(OK_FILL if ok else WARN_FILL)
    if not names:
        ws.cell(row=2, column=1, value="Chưa có SSID nào")
    widths(ws, [18] + [26] * len(devices) + [28])
    ws.freeze_panes = "B2"

    # --- Thiết bị
    ws = wb.create_sheet("Thiết bị")
    header(ws, 1, ["AP", "Địa chỉ", "Kết nối", "Số SSID", "Ghi chú / lỗi"])
    for r, d in enumerate(devices, 2):
        for c, v in enumerate([d["name"], d["host"], "online" if d["online"] else "offline", d.get("count", 0), d.get("error") or ""], 1):
            ws.cell(row=r, column=c, value=v)
        ws.cell(row=r, column=3).fill = fill(OK_FILL if d["online"] else BAD_FILL)
    widths(ws, [14, 20, 12, 10, 60])

    # --- Lịch sử
    ws = wb.create_sheet("Lịch sử thay đổi")
    header(ws, 1, ["Thời gian", "Nguồn", "AP", "SSID", "Việc", "Kết quả", "Chi tiết"])
    for r, h in enumerate(history, 2):
        vals = [h["time"].replace("T", " "), h["source"], h["device"], h["ssid"],
                ACTION_TEXT.get(h["action"], h["action"]), STATUS_TEXT.get(h["status"], h["status"]), h["detail"]]
        for c, v in enumerate(vals, 1):
            ws.cell(row=r, column=c, value=v)
        if h["status"] in ("rollback", "error"):
            ws.cell(row=r, column=6).fill = fill(BAD_FILL)
        elif h["status"] == "ok":
            ws.cell(row=r, column=6).fill = fill(OK_FILL)
    if not history:
        ws.cell(row=2, column=1, value="Chưa có thay đổi nào")
    widths(ws, [20, 10, 10, 16, 14, 16, 80])
    ws.freeze_panes = "A2"

    # --- Lịch bật/tắt
    ws = wb.create_sheet("Lịch bật tắt")
    header(ws, 1, ["SSID", "Bật lúc", "Tắt lúc", "Các ngày", "Trạng thái lịch"])
    for r, ru in enumerate(rules, 2):
        days = ", ".join(scheduler.DAY_NAMES[d] for d in ru["days"])
        for c, v in enumerate([ru["ssid"], ru["on"], ru["off"], days, "đang hoạt động" if ru.get("active", True) else "tạm tắt"], 1):
            ws.cell(row=r, column=c, value=v)
    if not rules:
        ws.cell(row=2, column=1, value="Chưa có lịch nào")
    widths(ws, [16, 10, 10, 50, 18])

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
