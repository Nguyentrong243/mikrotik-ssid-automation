#!/usr/bin/env python3
"""Giao diện web điều khiển SSID (chạy trên máy của em, mở http://127.0.0.1:5000).

    python webapp.py            # dùng AP thật trong config.yaml
    python webapp.py --mock     # AP giả lập (không cần máy ảo) - dùng làm demo dự phòng
"""
import argparse
import logging
import os
import secrets
import shutil
import threading
import time
import uuid
from datetime import datetime
from io import BytesIO
from concurrent.futures import ThreadPoolExecutor

import yaml
from flask import Flask, jsonify, render_template, request, send_file
from werkzeug.exceptions import HTTPException

import report
import scheduler
import ssid_manager as core

app = Flask(__name__)
log = logging.getLogger("ssid")

CTX = {
    "cfg_path": os.path.join(core.BASE, "config.yaml"),
    "password": os.environ.get("SSH_PASSWORD"),
    "mock": None,                      # FakeNetwork khi chạy --mock
    "token": secrets.token_urlsafe(16),
    "running": None,                   # id của job đang chạy
    "jobs": {},
}
CFG_LOCK = threading.Lock()
JOB_LOCK = threading.Lock()


# ------------------------------------------------------------------ tiện ích
class ApiError(Exception):
    def __init__(self, message, code=400):
        super().__init__(message)
        self.code = code


@app.errorhandler(ApiError)
def _api_error(e):
    return jsonify({"error": str(e)}), e.code


@app.errorhandler(core.ConfigError)
def _config_error(e):
    return jsonify({"error": str(e)}), 400


@app.errorhandler(Exception)
def _any_error(e):
    if isinstance(e, HTTPException):
        return e
    log.exception("Lỗi không lường trước")
    return jsonify({"error": f"Lỗi máy chủ: {type(e).__name__}: {e}"}), 500


@app.before_request
def _guard():
    # Chỉ nhận truy cập từ chính máy này, và mọi thao tác ghi phải có token của trang
    host = (request.host or "").rsplit(":", 1)[0]
    if host not in ("127.0.0.1", "localhost"):
        return jsonify({"error": "Chỉ cho phép truy cập từ localhost"}), 403
    if request.method != "GET" and request.headers.get("X-Token") != CTX["token"]:
        return jsonify({"error": "Thiếu hoặc sai token"}), 403


def read_cfg_file():
    path = CTX["cfg_path"]
    try:
        return core.load_config(path)
    except FileNotFoundError:
        raise ApiError(f"Không tìm thấy file cấu hình: {path}. Hãy chép config.yaml vào cùng thư mục với webapp.py.", 500)
    except yaml.YAMLError as e:
        raise ApiError(f"config.yaml bị lỗi cú pháp YAML: {e}")


def load_cfg():
    with CFG_LOCK:
        return read_cfg_file()


def mutate_cfg(fn):
    with CFG_LOCK:
        cfg = read_cfg_file()
        fn(cfg)
        core.save_config(CTX["cfg_path"], cfg)
        return cfg


def get_pwd():
    if CTX["mock"] is not None:
        return "mock"
    if not CTX["password"]:
        raise ApiError("Chưa nhập mật khẩu SSH của AP (ô ở góc trên bên phải).")
    return CTX["password"]


def online(host):
    return CTX["mock"].is_online(host) if CTX["mock"] is not None else core.check_online(host)


def body():
    return request.get_json(silent=True) or {}


# ----------------------------------------------------------------------- job
class ListHandler(logging.Handler):
    def __init__(self, sink):
        super().__init__()
        self.sink = sink
        self.setFormatter(logging.Formatter("%(asctime)s %(message)s", "%H:%M:%S"))

    def emit(self, record):
        self.sink.append(self.format(record))


def start_job(title, fn):
    with JOB_LOCK:
        if CTX["running"]:
            raise ApiError("Đang có một tác vụ chạy, vui lòng đợi xong rồi thử lại.", 409)
        jid = uuid.uuid4().hex[:8]
        job = {"id": jid, "title": title, "status": "running", "log": [], "results": [],
               "started": time.time()}
        CTX["jobs"][jid] = job
        CTX["running"] = jid
        for old in list(CTX["jobs"])[:-20]:  # chỉ giữ 20 job gần nhất
            CTX["jobs"].pop(old, None)

    def runner():
        handler = ListHandler(job["log"])
        log.addHandler(handler)
        try:
            job["results"] = fn()
        except Exception as e:  # noqa: BLE001
            job["log"].append(f"LỖI: {e}")
        finally:
            log.removeHandler(handler)
            job["status"] = "done"
            CTX["running"] = None

    threading.Thread(target=runner, daemon=True).start()
    return jid


# --------------------------------------------------------------------- trang
@app.get("/")
def index():
    return render_template("index.html", token=CTX["token"], mock=CTX["mock"] is not None)


# ------------------------------------------------------------- trạng thái
def public_ssids(cfg):
    """Cấu hình mong muốn (không trả mật khẩu Wi-Fi về trình duyệt)."""
    out = {}
    for s in cfg["ssids"]:
        out[s["name"]] = {"action": s["action"], "vlan": s.get("vlan"), "security": s.get("security"),
                          "has_passphrase": bool(s.get("passphrase"))}
    return out


@app.get("/api/meta")
def api_meta():
    cfg = load_cfg()
    return jsonify({"mode": cfg["mode"], "trunk": cfg["trunk_interface"], "mock": CTX["mock"] is not None,
                    "has_password": bool(CTX["password"]) or CTX["mock"] is not None,
                    "running": CTX["running"]})


@app.get("/api/status")
def api_status():
    """Online/offline từng AP (nhanh, không cần mật khẩu)."""
    cfg = load_cfg()
    with ThreadPoolExecutor(max_workers=8) as ex:
        flags = list(ex.map(lambda d: online(d["host"]), cfg["devices"]))
    return jsonify({"devices": [{"name": d["name"], "host": d["host"], "online": f}
                                for d, f in zip(cfg["devices"], flags)], "running": CTX["running"]})


def collect_state():
    """Đọc SSID thật trên từng AP (SSH song song)."""
    cfg = load_cfg()
    pwd = get_pwd()
    with ThreadPoolExecutor(max_workers=5) as ex:
        res = list(ex.map(lambda d: core.fetch_state(d, cfg, pwd), cfg["devices"]))
    devices, matrix = [], {}
    for d, r in zip(cfg["devices"], res):
        devices.append({"name": d["name"], "host": d["host"], "online": r["online"],
                        "error": r["error"], "count": len(r["state"])})
        for ssid, e in r["state"].items():
            matrix.setdefault(ssid, {})[d["name"]] = e
    return {"devices": devices, "matrix": matrix, "desired": public_ssids(cfg),
            "mode": cfg["mode"], "trunk": cfg["trunk_interface"], "checked_at": time.strftime("%H:%M:%S")}


@app.get("/api/state")
def api_state():
    return jsonify(collect_state())


@app.post("/api/password")
def api_password():
    pw = body().get("password", "")
    if not isinstance(pw, str) or not pw or len(pw) > 128:
        raise ApiError("Mật khẩu không hợp lệ")
    CTX["password"] = pw  # chỉ giữ trong bộ nhớ, không ghi ra file
    return jsonify({"ok": True})


# ------------------------------------------------------------- SSID / AP
def clean_ssid_payload(data, cfg, action):
    s = {"name": str(data.get("name", "")).strip(), "action": action}
    if action != "delete":
        vlan = data.get("vlan")
        s["vlan"] = int(vlan) if str(vlan).lstrip("-").isdigit() else None
        s["security"] = data.get("security", "open")
        if s["security"] == "wpa2-psk":
            pw = data.get("passphrase") or ""
            if not pw:  # dùng lại mật khẩu đã có trong config nếu không nhập mới
                old = next((x for x in cfg["ssids"] if x["name"] == s["name"] and x.get("passphrase")), None)
                pw = old["passphrase"] if old else ""
            s["passphrase"] = pw
    core.validate_ssid(s)
    return s


@app.post("/api/ssid")
def api_ssid_upsert():
    data = body()
    dry = bool(data.get("dry_run"))
    cfg = load_cfg()
    s = clean_ssid_payload(data, cfg, "update")  # update = tạo nếu chưa có, đổi nếu khác
    core.check_vlan_unique(s, cfg["ssids"], cfg["mode"])   # báo lỗi trùng VLAN trước khi lưu / gửi lệnh
    pwd = get_pwd()

    if not dry:
        def upsert(c):
            c["ssids"] = [x for x in c["ssids"] if x["name"] != s["name"]] + [dict(s)]
        cfg = mutate_cfg(upsert)

    def job():
        return core.run_all(cfg["devices"], cfg, pwd, dry, False, [s], None, "web")
    return jsonify({"job": start_job(f"{'[dry-run] ' if dry else ''}Áp dụng SSID {s['name']}", job)})


@app.post("/api/ssid/delete")
def api_ssid_delete():
    data = body()
    dry = bool(data.get("dry_run"))
    cfg = load_cfg()
    s = clean_ssid_payload(data, cfg, "delete")
    pwd = get_pwd()
    if not dry:
        cfg = mutate_cfg(lambda c: c.__setitem__("ssids", [x for x in c["ssids"] if x["name"] != s["name"]]))

    def job():
        return core.run_all(cfg["devices"], cfg, pwd, dry, False, [s], None, "web")
    return jsonify({"job": start_job(f"{'[dry-run] ' if dry else ''}Xóa SSID {s['name']}", job)})


@app.post("/api/apply")
def api_apply():
    """Áp dụng toàn bộ config.yaml (tùy chọn chỉ một AP)."""
    data = body()
    dry, backup, only = bool(data.get("dry_run")), bool(data.get("backup")), data.get("only")
    cfg = load_cfg()
    devs = [d for d in cfg["devices"] if not only or d["name"] == only]
    if not devs:
        raise ApiError("Không có AP nào khớp")
    try:
        core.check_config_vlans(cfg)
    except core.ConfigError as e:
        raise ApiError(f"config.yaml có hai SSID trùng VLAN: {e} Sửa hoặc xóa SSID trùng rồi áp dụng lại.")
    pwd = get_pwd()

    def job():
        return core.run_all(devs, cfg, pwd, dry, backup, None, None, "web")
    label = f"Đồng bộ {only}" if only else "Áp dụng config.yaml cho tất cả AP"
    return jsonify({"job": start_job(("[dry-run] " if dry else "") + label, job)})


@app.post("/api/devices")
def api_device_add():
    data = body()
    d = {"name": str(data.get("name", "")).strip(), "host": str(data.get("host", "")).strip()}
    core.validate_device(d)

    def add(c):
        if any(x["name"] == d["name"] or x["host"] == d["host"] for x in c["devices"]):
            raise ApiError("Tên hoặc địa chỉ AP đã tồn tại")
        c["devices"].append(d)
    mutate_cfg(add)
    return jsonify({"ok": True})


@app.delete("/api/devices/<name>")
def api_device_delete(name):
    def rm(c):
        if not any(x["name"] == name for x in c["devices"]):
            raise ApiError("Không tìm thấy AP", 404)
        c["devices"] = [x for x in c["devices"] if x["name"] != name]
    mutate_cfg(rm)  # chỉ bỏ AP khỏi danh sách quản lý, không đụng tới cấu hình trên AP
    return jsonify({"ok": True})


# ------------------------------------------------------ bật / tắt SSID, lịch
@app.post("/api/ssid/toggle")
def api_ssid_toggle():
    """Bật hoặc tắt ngay một SSID trên tất cả AP (không xóa cấu hình)."""
    data = body()
    name, enable, dry = str(data.get("name", "")).strip(), bool(data.get("enable")), bool(data.get("dry_run"))
    if not core.NAME_RE.match(name):
        raise ApiError("Tên SSID không hợp lệ")
    cfg = load_cfg()
    pwd = get_pwd()

    def job():
        return core.toggle_ssid(cfg["devices"], cfg, pwd, name, enable, dry, "web")
    return jsonify({"job": start_job(f"{'[dry-run] ' if dry else ''}{'Bật' if enable else 'Tắt'} SSID {name}", job)})


def describe_next(rule, now):
    ev = scheduler.next_event(rule, now)
    if not ev:
        return ""
    t, enable = ev
    when = "hôm nay" if t.date() == now.date() else ("ngày mai" if (t.date() - now.date()).days == 1 else scheduler.DAY_NAMES[t.weekday()])
    return f"{'Bật' if enable else 'Tắt'} lúc {t:%H:%M} {when}"


@app.get("/api/schedules")
def api_schedules():
    now = datetime.now()
    rules = scheduler.load_rules()
    out = [dict(r, next=describe_next(r, now) if r.get("active", True) else "đang tạm tắt",
                on_now=scheduler.should_be_on(r, now)) for r in rules]
    return jsonify({"rules": out, "now": f"{now:%H:%M:%S} {scheduler.DAY_NAMES[now.weekday()]}"})


@app.post("/api/schedules")
def api_schedule_add():
    return jsonify(scheduler.add_rule(body()))


@app.delete("/api/schedules/<rid>")
def api_schedule_delete(rid):
    scheduler.delete_rule(rid)
    return jsonify({"ok": True})


@app.post("/api/schedules/<rid>/active")
def api_schedule_active(rid):
    return jsonify(scheduler.set_active(rid, bool(body().get("active"))))


def run_schedule(rule, enable):
    """Được bộ lập lịch gọi khi tới mốc giờ. True = đã xử lý; False = đang bận, thử lại sau."""
    verb = "enable" if enable else "disable"
    try:
        cfg = load_cfg()
        pwd = get_pwd()
    except ApiError as e:
        core.log_event("schedule", "-", rule["ssid"], verb, "error", f"Lịch không chạy được: {e}")
        return True
    try:
        start_job(f"Lịch: {'Bật' if enable else 'Tắt'} {rule['ssid']}",
                  lambda: core.toggle_ssid(cfg["devices"], cfg, pwd, rule["ssid"], enable, False, "schedule"))
    except ApiError:
        return False
    return True


# ---------------------------------------------------------------- báo cáo
@app.get("/api/report.xlsx")
def api_report():
    try:
        import openpyxl  # noqa: F401
    except ImportError:
        raise ApiError("Chưa cài openpyxl. Chạy: pip install -r requirements.txt", 500)
    state = collect_state()
    data = report.build_xlsx(state, core.read_history(500), scheduler.load_rules(), state["mode"], state["trunk"])
    return send_file(BytesIO(data), as_attachment=True,
                     download_name=f"bao-cao-ssid-{datetime.now():%Y%m%d-%H%M}.xlsx",
                     mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


# ----------------------------------------------------------- lịch sử, snapshot
@app.get("/api/history")
def api_history():
    return jsonify(core.read_history(min(int(request.args.get("limit", 100)), 500)))


@app.get("/api/snapshots")
def api_snapshots():
    return jsonify(core.list_snapshots(request.args.get("device")))


@app.post("/api/restore")
def api_restore():
    data = body()
    dry = bool(data.get("dry_run"))
    cfg = load_cfg()
    snap = core.load_snapshot(str(data.get("snapshot", "")))
    dev = next((d for d in cfg["devices"] if d["name"] == snap.get("device")), None)
    if not dev:
        raise ApiError("AP của snapshot này không còn trong danh sách quản lý")
    if cfg["mode"] == "real" and any(e.get("sec") == "wpa2-psk" for e in snap["state"].values()):
        raise ApiError("Chế độ real không khôi phục được SSID WPA2 vì snapshot không lưu mật khẩu")
    pwd = get_pwd()

    def job():
        return core.run_all([dev], cfg, pwd, dry, False, None, {dev["name"]: snap["state"]}, "restore")
    return jsonify({"job": start_job(f"{'[dry-run] ' if dry else ''}Khôi phục {dev['name']} từ snapshot", job)})


@app.get("/api/jobs/<jid>")
def api_job(jid):
    job = CTX["jobs"].get(jid)
    if not job:
        raise ApiError("Không tìm thấy tác vụ", 404)
    return jsonify(job)


# ------------------------------------------------------- giả lập lỗi (--mock)
@app.post("/api/mock/<kind>")
def api_mock(kind):
    net = CTX["mock"]
    if net is None:
        raise ApiError("Chỉ có ở chế độ --mock", 404)
    data = body()
    r = net.by_name(data.get("name"))
    if not r:
        raise ApiError("Không tìm thấy AP giả lập", 404)
    if kind == "offline":
        r.online = not bool(data.get("on"))
    elif kind == "failvlan":
        r.fail_vlan = bool(data.get("on"))
    else:
        raise ApiError("Không hỗ trợ", 404)
    return jsonify({"ok": True})


@app.get("/api/mock")
def api_mock_state():
    net = CTX["mock"]
    if net is None:
        return jsonify([])
    return jsonify([{"name": r.name, "offline": not r.online, "failvlan": r.fail_vlan}
                    for r in net.routers.values()])


# ---------------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--mock", action="store_true", help="dùng AP giả lập, không cần máy ảo")
    ap.add_argument("--port", type=int, default=5000)
    ap.add_argument("-c", "--config", default=None)
    args = ap.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
                        handlers=[logging.FileHandler(core.LOG_FILE, encoding="utf-8")])
    log.setLevel(logging.INFO)
    logging.getLogger("werkzeug").setLevel(logging.WARNING)

    if args.mock:
        import fake_router
        CTX["mock"] = fake_router.make_demo_network()
        core.ConnectHandler = CTX["mock"].ConnectHandler
        core.HISTORY_FILE = os.path.join(core.BASE, "history.mock.jsonl")  # tách riêng khỏi dữ liệu thật
        core.SNAP_DIR = os.path.join(core.BASE, "snapshots-mock")
        scheduler.SCHED_FILE = os.path.join(core.BASE, "schedules.mock.json")
        CTX["cfg_path"] = args.config or os.path.join(core.BASE, "config.mock.yaml")
        if not os.path.exists(CTX["cfg_path"]):
            core.save_config(CTX["cfg_path"], {
                "mode": "simulate", "trunk_interface": "ether1",
                "devices": [{"name": "AP1", "host": "192.168.1.201", "device_type": "mikrotik_routeros", "username": "admin"},
                            {"name": "AP2", "host": "192.168.1.202", "device_type": "mikrotik_routeros", "username": "admin"}],
                "ssids": [{"name": "CORP-WIFI", "vlan": 10, "security": "wpa2-psk", "passphrase": "MatKhau@123", "action": "create"},
                          {"name": "GUEST-WIFI", "vlan": 20, "security": "open", "action": "create"}]})
        print("CHẾ ĐỘ GIẢ LẬP: AP1, AP2 đã có sẵn 2 SSID; AP3 (192.168.1.203) còn trống để demo 'Thêm AP'.")
    elif args.config:
        CTX["cfg_path"] = os.path.abspath(args.config)

    print(f"File cấu hình đang dùng: {CTX['cfg_path']}" + ("" if os.path.exists(CTX["cfg_path"]) else "  <-- KHÔNG TỒN TẠI"))
    scheduler.Scheduler(run_schedule).start()
    print(f"Mở trình duyệt: http://127.0.0.1:{args.port}")
    app.run(host="127.0.0.1", port=args.port, threaded=True)


if __name__ == "__main__":
    main()
