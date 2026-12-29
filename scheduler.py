"""Lập lịch bật / tắt SSID theo giờ (ví dụ: SSID khách chỉ phát trong giờ hành chính).

Mỗi quy tắc: SSID, giờ bật, giờ tắt, các ngày trong tuần. Cứ vài giây bộ lập lịch kiểm tra
"bây giờ SSID nên bật hay tắt?"; khi kết quả đổi so với lần trước thì gọi hàm run_fn để bật / tắt.
Không có quy tắc nào được áp dụng ngay lúc khởi động hay lúc vừa tạo, chỉ áp dụng khi tới mốc giờ.
"""
import json
import os
import re
import threading
import time
import uuid
from datetime import datetime, timedelta

import ssid_manager as core

SCHED_FILE = os.path.join(core.BASE, "schedules.json")
TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
DAY_NAMES = ["Thứ 2", "Thứ 3", "Thứ 4", "Thứ 5", "Thứ 6", "Thứ 7", "Chủ nhật"]
_lock = threading.Lock()


def validate_rule(data):
    """Kiểm tra và làm sạch dữ liệu một quy tắc; lỗi thì raise ConfigError."""
    name = str(data.get("ssid", "")).strip()
    if not core.NAME_RE.match(name):
        raise core.ConfigError(f"Tên SSID không hợp lệ: {name!r}")
    on, off = str(data.get("on", "")), str(data.get("off", ""))
    if not TIME_RE.match(on) or not TIME_RE.match(off):
        raise core.ConfigError("Giờ phải có dạng HH:MM, ví dụ 07:30")
    if on >= off:
        raise core.ConfigError("Giờ bật phải sớm hơn giờ tắt trong cùng một ngày")
    days = data.get("days")
    if not isinstance(days, list) or not days or any(isinstance(d, bool) or not isinstance(d, int) or not 0 <= d <= 6 for d in days):
        raise core.ConfigError("Hãy chọn ít nhất một ngày trong tuần")
    return {"ssid": name, "on": on, "off": off, "days": sorted(set(days)), "active": bool(data.get("active", True))}


def load_rules():
    with _lock:
        if not os.path.exists(SCHED_FILE):
            return []
        try:
            with open(SCHED_FILE, encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            return []


def save_rules(rules):
    with _lock:
        tmp = SCHED_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(rules, f, ensure_ascii=False, indent=1)
        os.replace(tmp, SCHED_FILE)


def add_rule(data):
    rule = validate_rule(data)
    rule["id"] = uuid.uuid4().hex[:8]
    rules = load_rules()
    rules.append(rule)
    save_rules(rules)
    return rule


def delete_rule(rid):
    rules = load_rules()
    new = [r for r in rules if r.get("id") != rid]
    if len(new) == len(rules):
        raise core.ConfigError("Không tìm thấy lịch này")
    save_rules(new)


def set_active(rid, active):
    rules = load_rules()
    for r in rules:
        if r.get("id") == rid:
            r["active"] = bool(active)
            save_rules(rules)
            return r
    raise core.ConfigError("Không tìm thấy lịch này")


def should_be_on(rule, now):
    """SSID có nên đang bật vào thời điểm now không (theo quy tắc này)."""
    return now.weekday() in rule["days"] and rule["on"] <= now.strftime("%H:%M") < rule["off"]


def next_event(rule, now):
    """Mốc chuyển trạng thái kế tiếp: (datetime, True nếu là bật / False nếu là tắt) hoặc None."""
    best = None
    for off_days in range(8):
        day = (now + timedelta(days=off_days)).date()
        if day.weekday() not in rule["days"]:
            continue
        for hhmm, enable in ((rule["on"], True), (rule["off"], False)):
            h, m = map(int, hhmm.split(":"))
            t = datetime(day.year, day.month, day.day, h, m)
            if t > now and (best is None or t < best[0]):
                best = (t, enable)
    return best


class Scheduler:
    """run_fn(rule, enable) -> True nếu đã xử lý (hoặc bỏ qua có chủ ý), False nếu đang bận, thử lại sau."""

    def __init__(self, run_fn, interval=10):
        self.run_fn, self.interval = run_fn, interval
        self.applied = {}   # id -> trạng thái (bật/tắt) lần cuối đã áp dụng
        self._stop = threading.Event()

    def tick(self, now=None):
        now = now or datetime.now()
        rules = [r for r in load_rules() if r.get("active", True)]
        live = {r["id"] for r in rules}
        for rid in list(self.applied):
            if rid not in live:     # lịch bị xóa hoặc tạm tắt -> quên trạng thái cũ
                del self.applied[rid]
        for r in rules:
            want = should_be_on(r, now)
            prev = self.applied.get(r["id"])
            if prev is None:
                self.applied[r["id"]] = want    # lần đầu thấy lịch: ghi nhận, chưa làm gì
            elif want != prev and self.run_fn(r, want):
                self.applied[r["id"]] = want

    def _loop(self):
        while not self._stop.wait(self.interval):
            try:
                self.tick()
            except Exception:  # noqa: BLE001  một lần lỗi không làm dừng bộ lập lịch
                core.log.exception("Lỗi bộ lập lịch")

    def start(self):
        threading.Thread(target=self._loop, daemon=True, name="scheduler").start()

    def stop(self):
        self._stop.set()
