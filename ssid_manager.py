#!/usr/bin/env python3
"""Tự động tạo / sửa / xóa SSID trên nhiều AP MikroTik bằng Python + Netmiko.

Dùng qua dòng lệnh (file này) hoặc qua giao diện web (webapp.py).

    python ssid_manager.py apply            # áp dụng config.yaml lên tất cả AP
    python ssid_manager.py apply --dry-run  # chỉ in lệnh sẽ chạy, không thay đổi gì
    python ssid_manager.py apply --only AP1 --backup
    python ssid_manager.py list             # xem SSID hiện có trên từng AP
    python ssid_manager.py history          # lịch sử thay đổi
    python ssid_manager.py snapshots        # danh sách snapshot (trước mỗi lần đổi)
    python ssid_manager.py restore --only AP1 --snapshot <tên file>
"""
import argparse
import getpass
import json
import logging
import os
import re
import shutil
import socket
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

import yaml

try:
    from netmiko import ConnectHandler
except ImportError:  # vẫn import được để chạy giả lập / kiểm thử offline
    ConnectHandler = None

BASE = os.path.dirname(os.path.abspath(__file__))
LOG_FILE = os.path.join(BASE, "ssid_manager.log")
HISTORY_FILE = os.path.join(BASE, "history.jsonl")
SNAP_DIR = os.path.join(BASE, "snapshots")

NAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,12}$")
DEV_NAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,16}$")
HOST_RE = re.compile(r"^[A-Za-z0-9.-]{1,253}$")
# Ký tự làm hỏng chuỗi trong dấu nháy kép của RouterOS -> không cho vào passphrase
BAD_PASS_RE = re.compile(r'["\\$\[\]?`\x00-\x1f\x7f]')
ERROR_WORDS = ("failure", "bad command", "expected", "invalid", "no such item",
               "syntax error", "input does not match")
STATE_RE = re.compile(r"comment=SSID=([^|\s\"]+)\|vlan=(\d+)\|sec=([^\s\"]+)")

log = logging.getLogger("ssid")
_hist_lock = threading.Lock()


class ConfigError(ValueError):
    """Cấu hình không hợp lệ (tên SSID, VLAN, mật khẩu, địa chỉ AP...)."""


# ---------------------------------------------------------------- cấu hình
def validate_device(d):
    d["name"] = str(d.get("name", ""))
    d["host"] = str(d.get("host", ""))
    if not DEV_NAME_RE.match(d["name"]):
        raise ConfigError(f"Tên AP không hợp lệ: {d['name']!r} (chữ/số/-/_, tối đa 16 ký tự)")
    if not HOST_RE.match(d["host"]):
        raise ConfigError(f"Địa chỉ AP không hợp lệ: {d['host']!r}")
    d.setdefault("device_type", "mikrotik_routeros")
    d.setdefault("username", "admin")


def validate_ssid(s, need_passphrase=True):
    s["name"] = str(s.get("name", ""))
    if not NAME_RE.match(s["name"]):
        raise ConfigError(f"Tên SSID không hợp lệ: {s['name']!r} (chữ/số/-/_, tối đa 12 ký tự)")
    if s.get("action") not in ("create", "update", "delete"):
        raise ConfigError(f"{s['name']}: action phải là create/update/delete")
    if s["action"] == "delete":
        return
    vlan = s.get("vlan")
    if isinstance(vlan, bool) or not isinstance(vlan, int) or not 1 <= vlan <= 4094:
        raise ConfigError(f"{s['name']}: vlan phải là số 1-4094")
    s.setdefault("security", "open")
    if s["security"] not in ("open", "wpa2-psk"):
        raise ConfigError(f"{s['name']}: security phải là open hoặc wpa2-psk")
    if s["security"] == "wpa2-psk" and need_passphrase:
        p = str(s.get("passphrase", ""))
        if not 8 <= len(p) <= 63:
            raise ConfigError(f"{s['name']}: wpa2-psk cần passphrase 8-63 ký tự")
        if BAD_PASS_RE.search(p):
            raise ConfigError(f"{s['name']}: passphrase không được chứa \" \\ $ [ ] ? ` hoặc ký tự điều khiển")
        s["passphrase"] = p


def vlan_owner(s, ssids):
    """Tên SSID khác (không bị xóa) đang dùng cùng VLAN với s, hoặc None."""
    for x in ssids:
        if x["name"] != s["name"] and x.get("action") != "delete" and x.get("vlan") == s.get("vlan"):
            return x["name"]
    return None


def check_vlan_unique(s, ssids, mode="simulate"):
    """Chế độ mô phỏng: mỗi SSID là một VLAN trên cùng cổng trunk, RouterOS không cho hai VLAN cùng ID
    (lỗi 'already have such vlan'). Báo lỗi sớm, trước khi gửi bất kỳ lệnh nào tới AP."""
    if mode != "simulate" or s.get("action") == "delete":
        return
    other = vlan_owner(s, ssids)
    if other:
        raise ConfigError(f"VLAN {s['vlan']} đã được SSID {other} dùng. "
                          f"Mỗi SSID phải dùng một VLAN khác nhau, hãy chọn số VLAN khác cho {s['name']}.")


def check_config_vlans(cfg):
    """Kiểm tra cả file cấu hình: không có hai SSID (còn hiệu lực) trùng VLAN."""
    seen = []
    for s in cfg["ssids"]:
        check_vlan_unique(s, seen, cfg["mode"])
        seen.append(s)


def load_config(path):
    with open(path, encoding="utf-8") as f:
        cfg = yaml.safe_load(f) or {}
    cfg.setdefault("mode", "simulate")
    cfg.setdefault("trunk_interface", "ether1")
    cfg.setdefault("devices", [])
    cfg.setdefault("ssids", [])
    if cfg["mode"] not in ("simulate", "real"):
        raise ConfigError("mode phải là simulate hoặc real")
    if not re.match(r"^[A-Za-z0-9_.-]{1,30}$", str(cfg["trunk_interface"])):
        raise ConfigError("trunk_interface không hợp lệ")
    names = set()
    for d in cfg["devices"]:
        validate_device(d)
        if d["name"] in names:
            raise ConfigError(f"Trùng tên AP: {d['name']}")
        names.add(d["name"])
    for s in cfg["ssids"]:
        validate_ssid(s)
    return cfg


def save_config(path, cfg):
    """Ghi config.yaml (giữ bản cũ ở .bak; chú thích trong file cũ không được giữ lại)."""
    if os.path.exists(path):
        shutil.copy2(path, path + ".bak")
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write("# File được ghi tự động bởi chương trình. Bản trước đó (kèm chú thích) nằm ở config.yaml.bak\n")
        yaml.safe_dump(cfg, f, allow_unicode=True, sort_keys=False)
    os.replace(tmp, path)


# ------------------------------------------------------- sinh lệnh RouterOS
def comment_of(s):
    return f"SSID={s['name']}|vlan={s['vlan']}|sec={s['security']}"


def cmds_create(s, cfg):
    n, trunk = s["name"], cfg["trunk_interface"]
    if cfg["mode"] == "simulate":
        br, vl = f"br-{n}", f"vl-{n}"
        return [
            f'/interface bridge add name={br} comment="{comment_of(s)}"',
            f'/interface vlan add name={vl} vlan-id={s["vlan"]} interface={trunk} comment="{comment_of(s)}"',
            f"/interface bridge port add bridge={br} interface={vl}",
        ]
    # mode real: cần gói wireless
    if s["security"] == "wpa2-psk":
        prof = (f'/interface wireless security-profiles add name=sp-{n} mode=dynamic-keys '
                f'authentication-types=wpa2-psk wpa2-pre-shared-key="{s["passphrase"]}"')
    else:
        prof = f"/interface wireless security-profiles add name=sp-{n} mode=none"
    return [
        prof,
        f'/interface wireless add name=wl-{n} ssid={n} master-interface={trunk} '
        f'security-profile=sp-{n} vlan-mode=use-tag vlan-id={s["vlan"]} '
        f'disabled=no comment="{comment_of(s)}"',
    ]


def cmds_update(s, cfg):
    n = s["name"]
    if cfg["mode"] == "simulate":
        return [
            f'/interface bridge set [find name=br-{n}] comment="{comment_of(s)}"',
            f'/interface vlan set [find name=vl-{n}] vlan-id={s["vlan"]} comment="{comment_of(s)}"',
        ]
    # real: xóa rồi tạo lại để áp dụng đồng nhất (đổi security/VLAN)
    return cmds_delete(s, cfg) + cmds_create(s, cfg)


def cmds_delete(s, cfg):
    n = s["name"]
    if cfg["mode"] == "simulate":
        return [
            f"/interface bridge port remove [find bridge=br-{n}]",
            f"/interface vlan remove [find name=vl-{n}]",
            f"/interface bridge remove [find name=br-{n}]",
        ]
    return [
        f"/interface wireless remove [find name=wl-{n}]",
        f"/interface wireless security-profiles remove [find name=sp-{n}]",
    ]


def cmds_toggle(name, enable, cfg):
    """Bật / tắt một SSID mà không xóa cấu hình (dùng cho lập lịch)."""
    verb = "enable" if enable else "disable"
    if cfg["mode"] == "simulate":
        return [f"/interface vlan {verb} [find name=vl-{name}]"]
    return [f"/interface wireless {verb} [find name=wl-{name}]"]


# --------------------------------------------------------- kết nối / trạng thái
def connect(dev, password):
    if ConnectHandler is None:
        raise RuntimeError("Chưa cài netmiko: pip install netmiko")
    info = {k: dev[k] for k in ("host", "device_type", "username")}
    return ConnectHandler(**info, password=password, conn_timeout=20)


def check_online(host, port=22, timeout=1.5):
    """Kiểm tra nhanh AP có mở cổng SSH không (không cần mật khẩu)."""
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _disabled_ssids(out):
    """Các SSID đang bị tắt (RouterOS đánh cờ X trước name= trong bản in terse)."""
    dis = set()
    for line in out.splitlines():
        m, st = re.match(r"\s*\d+\s+(.*?)\bname=", line), STATE_RE.search(line)
        if m and st and "X" in m.group(1).split():
            dis.add(st.group(1))
    return dis


def get_state(conn, cfg):
    """{tên_ssid: {'vlan': int, 'sec': str, 'partial': bool, 'enabled': bool}} đang có trên thiết bị.

    partial=True: SSID bị tạo dở (ví dụ có bridge nhưng thiếu VLAN, hoặc ngược lại).
    enabled=False: SSID đang bị tắt (ví dụ do lịch bật/tắt)."""
    sim = cfg["mode"] == "simulate"
    path = "/interface bridge" if sim else "/interface wireless"
    out = conn.send_command(f'{path} print terse where comment~"SSID="')
    state = {m.group(1): {"vlan": int(m.group(2)), "sec": m.group(3), "partial": False, "enabled": True}
             for m in STATE_RE.finditer(out)}
    dis = _disabled_ssids(out) if not sim else set()
    if sim:
        out = conn.send_command('/interface vlan print terse where comment~"SSID="')
        have = {m.group(1): (int(m.group(2)), m.group(3)) for m in STATE_RE.finditer(out)}
        dis = _disabled_ssids(out)
        for n, e in state.items():
            if n not in have or have[n][0] != e["vlan"]:
                e["partial"] = True
        for n, (vlan, sec) in have.items():
            if n not in state:  # có VLAN mà không có bridge
                state[n] = {"vlan": vlan, "sec": sec, "partial": True, "enabled": True}
    for n in dis:
        if n in state:
            state[n]["enabled"] = False
    return state


def fetch_state(dev, cfg, password):
    """Đọc trạng thái một AP. Trả về {'online', 'state', 'error'}."""
    try:
        with connect(dev, password) as conn:
            return {"online": True, "state": get_state(conn, cfg), "error": None}
    except Exception as e:
        return {"online": False, "state": {}, "error": str(e).strip().splitlines()[0][:200] if str(e).strip() else type(e).__name__}


def run(conn, dev, cmds, dry):
    for c in cmds:
        shown = re.sub(r'(pre-shared-key=)"[^"]*"', r'\1"***"', c)  # không log mật khẩu
        if dry:
            log.info("[%s] (dry-run) %s", dev, shown)
            continue
        out = conn.send_command(c)
        if any(w in out.lower() for w in ERROR_WORDS):
            raise RuntimeError(f"Lệnh lỗi: {shown} -> {out.strip()}")
        log.info("[%s] OK %s", dev, shown)


# ----------------------------------------------------- lịch sử + snapshot
def log_event(source, device, ssid, action, status, detail=""):
    rec = {"time": datetime.now().isoformat(timespec="seconds"), "source": source,
           "device": device, "ssid": ssid, "action": action, "status": status, "detail": detail}
    with _hist_lock:
        with open(HISTORY_FILE, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def read_history(limit=200):
    if not os.path.exists(HISTORY_FILE):
        return []
    with open(HISTORY_FILE, encoding="utf-8") as f:
        lines = f.readlines()[-limit:]
    out = []
    for ln in lines:
        try:
            out.append(json.loads(ln))
        except ValueError:
            continue
    return out[::-1]


def save_snapshot(device, cfg, state):
    os.makedirs(SNAP_DIR, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    name = f"{stamp}-{device}.json"
    with open(os.path.join(SNAP_DIR, name), "w", encoding="utf-8") as f:
        json.dump({"device": device, "time": datetime.now().isoformat(timespec="seconds"),
                   "mode": cfg["mode"], "state": state}, f, ensure_ascii=False, indent=1)
    return name


def list_snapshots(device=None):
    if not os.path.isdir(SNAP_DIR):
        return []
    out = []
    for fn in sorted(os.listdir(SNAP_DIR), reverse=True):
        if not fn.endswith(".json"):
            continue
        try:
            with open(os.path.join(SNAP_DIR, fn), encoding="utf-8") as f:
                d = json.load(f)
        except (OSError, ValueError):
            continue
        if device and d.get("device") != device:
            continue
        out.append({"file": fn, "device": d.get("device"), "time": d.get("time"),
                    "mode": d.get("mode"), "count": len(d.get("state", {})),
                    "ssids": sorted(d.get("state", {}))})
    return out


def load_snapshot(fn):
    if os.path.basename(fn) != fn or not fn.endswith(".json"):
        raise ConfigError("Tên snapshot không hợp lệ")
    path = os.path.join(SNAP_DIR, fn)
    if not os.path.isfile(path):
        raise ConfigError("Không tìm thấy snapshot")
    with open(path, encoding="utf-8") as f:
        return json.load(f)


# --------------------------------------------------------------- xử lý 1 AP
def plan_step(s, cur, cfg):
    """Quyết định việc cần làm cho một SSID: (loại, thông báo)."""
    act, partial = s["action"], bool(cur and cur.get("partial"))
    if act == "create":
        if not cur:
            return "create", "tạo mới"
        if partial:
            return "repair", "sửa lỗi dở dang (dọn rồi tạo lại)"
        return "skip", "đã tồn tại -> bỏ qua"
    if act == "update":
        if not cur:
            return "create", "chưa có -> tạo mới"
        if partial:
            return "repair", "sửa lỗi dở dang (dọn rồi tạo lại)"
        if cur["vlan"] == s["vlan"] and cur["sec"] == s["security"] and cfg["mode"] == "simulate":
            return "skip", "không đổi"
        return "update", f"cập nhật (VLAN {cur['vlan']}->{s['vlan']}, bảo mật {cur['sec']}->{s['security']})"
    if not cur:
        return "skip", "không tồn tại -> bỏ qua"
    return "delete", "đã xóa"


def exec_step(conn, dev, s, cfg, kind, dry):
    if kind == "create":
        run(conn, dev, cmds_create(s, cfg), dry)
    elif kind == "repair":
        run(conn, dev, cmds_delete(s, cfg), dry)
        run(conn, dev, cmds_create(s, cfg), dry)
    elif kind == "update":
        run(conn, dev, cmds_update(s, cfg), dry)
    elif kind == "delete":
        run(conn, dev, cmds_delete(s, cfg), dry)


def rollback(conn, dev, s, cur, cfg, kind):
    """Dọn phần đã làm dở của một SSID khi lệnh lỗi giữa chừng. Trả về ghi chú."""
    if kind in ("create", "repair"):
        cmds, note = cmds_delete(s, cfg), "đã dọn phần tạo dở"
    elif kind == "update" and cfg["mode"] == "simulate" and cur and not cur.get("partial"):
        old = {"name": s["name"], "vlan": cur["vlan"], "security": cur["sec"]}
        cmds, note = cmds_update(old, cfg), "đã khôi phục giá trị cũ"
    else:
        return "không tự rollback được, cần kiểm tra thủ công"
    failed = False
    for c in cmds:
        try:
            conn.send_command(c)
        except Exception:
            failed = True
    if failed:
        return "rollback thất bại, cần kiểm tra thủ công"
    log.warning("[%s] ROLLBACK %s: %s", dev, s["name"], note)
    return note


def ssids_from_target(target, current):
    """Danh sách việc cần làm để đưa AP về đúng trạng thái trong snapshot."""
    todo = []
    for n, e in target.items():
        if e.get("partial") or e.get("sec") in (None, "?"):
            continue
        todo.append({"name": n, "vlan": e["vlan"], "security": e["sec"], "action": "update"})
    for n in current:
        if n not in target:
            todo.append({"name": n, "action": "delete"})
    return todo


def process_device(dev, cfg, password, dry=False, backup=False, ssids=None,
                   target_state=None, source="cli"):
    name = dev["name"]
    result = {"device": name, "ok": True, "details": [], "changes": 0}
    try:
        with connect(dev, password) as conn:
            if backup and not dry:
                fname = f"backup-{name}-{datetime.now():%Y%m%d-%H%M%S}"
                conn.send_command(f"/export file={fname}")
                result["details"].append(f"backup: {fname}.rsc (trên AP)")
            state = get_state(conn, cfg)
            if target_state is not None:
                todo = ssids_from_target(target_state, state)
            else:
                todo = cfg["ssids"] if ssids is None else ssids

            plan = [(s, state.get(s["name"])) + plan_step(s, state.get(s["name"]), cfg) for s in todo]
            if not dry and any(k != "skip" for _, _, k, _ in plan):
                snap = save_snapshot(name, cfg, state)  # chụp trạng thái trước khi đổi
                result["details"].append(f"snapshot: {snap}")

            for s, cur, kind, msg in plan:
                n = s["name"]
                if kind == "skip":
                    result["details"].append(f"{n}: {msg}")
                    if not dry:
                        log_event(source, name, n, s["action"], "skipped", msg)
                    continue
                try:
                    exec_step(conn, name, s, cfg, kind, dry)
                    result["details"].append(f"{n}: {msg}")
                    result["changes"] += 1
                    if not dry:
                        log_event(source, name, n, kind, "ok", msg)
                except Exception as e:  # lỗi một SSID: rollback rồi làm tiếp SSID khác
                    note = rollback(conn, name, s, cur, cfg, kind)
                    result["ok"] = False
                    result["details"].append(f"{n}: LỖI ({e}) -> rollback: {note}")
                    log.error("[%s] %s: %s", name, n, e)
                    log_event(source, name, n, kind, "rollback", f"{e} | {note}")

            if not dry:  # kiểm tra lại sau khi cấu hình
                after = get_state(conn, cfg)
                for s, _, kind, _ in plan:
                    n = s["name"]
                    if s["action"] == "delete" or kind == "delete":
                        good = n not in after
                    else:
                        e = after.get(n)
                        good = bool(e) and not e["partial"] and e["vlan"] == s["vlan"] and e["sec"] == s["security"]
                    result["details"].append(f"kiểm tra {n}: {'ĐẠT' if good else 'KHÔNG ĐẠT'}")
                    if not good:
                        result["ok"] = False
    except Exception as e:  # lỗi một AP không làm dừng các AP khác
        result["ok"] = False
        msg = str(e).strip().splitlines()[0][:200] if str(e).strip() else type(e).__name__
        result["details"].append(f"LỖI: {msg}")
        log.error("[%s] %s", name, msg)
        if not dry:
            log_event(source, name, "-", "connect", "error", msg)
    return result


def run_all(devices, cfg, password, dry=False, backup=False, ssids=None,
            target_for=None, source="cli", workers=5):
    """Chạy song song trên nhiều AP. target_for: {tên_ap: state} khi khôi phục snapshot."""
    def one(d):
        t = target_for.get(d["name"]) if target_for else None
        return process_device(d, cfg, password, dry, backup, ssids, t, source)
    with ThreadPoolExecutor(max_workers=workers) as ex:
        return list(ex.map(one, devices))


def toggle_device(dev, cfg, password, ssid, enable, dry=False, source="cli"):
    """Bật / tắt một SSID trên một AP (không xóa cấu hình)."""
    name, verb = dev["name"], ("bật" if enable else "tắt")
    result = {"device": name, "ok": True, "details": [], "changes": 0}
    try:
        with connect(dev, password) as conn:
            cur = get_state(conn, cfg).get(ssid)
            if not cur:
                result["details"].append(f"{ssid}: không có trên AP này -> bỏ qua")
            elif cur["partial"]:
                result["ok"] = False
                result["details"].append(f"{ssid}: đang tạo dở, hãy Đồng bộ trước rồi mới {verb}")
            elif cur["enabled"] == enable and not dry:
                result["details"].append(f"{ssid}: đã {verb} sẵn -> bỏ qua")
            else:
                run(conn, name, cmds_toggle(ssid, enable, cfg), dry)
                result["details"].append(f"{ssid}: đã {verb}")
                result["changes"] += 1
                if not dry:
                    log_event(source, name, ssid, "enable" if enable else "disable", "ok", f"đã {verb} SSID")
                    after = get_state(conn, cfg).get(ssid)
                    good = bool(after) and after["enabled"] == enable
                    result["details"].append(f"kiểm tra {ssid}: {'ĐẠT' if good else 'KHÔNG ĐẠT'}")
                    result["ok"] = good
    except Exception as e:  # lỗi một AP không làm dừng các AP khác
        result["ok"] = False
        msg = str(e).strip().splitlines()[0][:200] if str(e).strip() else type(e).__name__
        result["details"].append(f"LỖI: {msg}")
        log.error("[%s] %s", name, msg)
        if not dry:
            log_event(source, name, ssid, "enable" if enable else "disable", "error", msg)
    return result


def toggle_ssid(devices, cfg, password, ssid, enable, dry=False, source="cli", workers=5):
    """Bật / tắt một SSID trên nhiều AP song song."""
    with ThreadPoolExecutor(max_workers=workers) as ex:
        return list(ex.map(lambda d: toggle_device(d, cfg, password, ssid, enable, dry, source), devices))


# ------------------------------------------------------------------- main
def print_results(results):
    print("\n===== KẾT QUẢ =====")
    for r in results:
        print(f"{r['device']}: {'THÀNH CÔNG' if r['ok'] else 'CÓ LỖI'}")
        for line in r["details"]:
            print("   -", line)


def main():
    ap = argparse.ArgumentParser(description="Quản lý SSID đồng nhất trên nhiều AP")
    ap.add_argument("command", choices=["apply", "list", "history", "snapshots", "restore"])
    ap.add_argument("-c", "--config", default=os.path.join(BASE, "config.yaml"))
    ap.add_argument("--dry-run", action="store_true", help="chỉ in lệnh, không thay đổi")
    ap.add_argument("--only", help="chỉ chạy trên AP có tên này, ví dụ AP1")
    ap.add_argument("--backup", action="store_true", help="export cấu hình trước khi đổi")
    ap.add_argument("--snapshot", help="tên file snapshot (dùng với restore)")
    ap.add_argument("--workers", type=int, default=5)
    args = ap.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
                        handlers=[logging.FileHandler(LOG_FILE, encoding="utf-8"),
                                  logging.StreamHandler()])
    if args.command == "history":
        for r in reversed(read_history(50)):
            print(f"{r['time']} [{r['source']}] {r['device']} {r['ssid']} {r['action']} -> {r['status']} {r['detail']}")
        return
    if args.command == "snapshots":
        for s in list_snapshots(args.only):
            print(f"{s['file']}  {s['device']}  {s['count']} SSID: {', '.join(s['ssids'])}")
        return

    try:
        cfg = load_config(args.config)
    except ConfigError as e:
        sys.exit(str(e))
    devices = [d for d in cfg["devices"] if not args.only or d["name"] == args.only]
    if not devices:
        sys.exit("Không có AP nào khớp --only")
    if args.command == "apply":
        try:
            check_config_vlans(cfg)
        except ConfigError as e:
            sys.exit(f"config.yaml lỗi: {e}")
    password = os.environ.get("SSH_PASSWORD") or getpass.getpass("Mật khẩu SSH của AP: ")

    if args.command == "list":
        for d in devices:
            r = fetch_state(d, cfg, password)
            if r["error"]:
                print(f"[{d['name']}] LỖI: {r['error']}")
            else:
                print(f"[{d['name']}] {r['state'] or 'chưa có SSID nào'}")
        return

    if args.command == "restore":
        if not args.snapshot or not args.only:
            sys.exit("restore cần --only <AP> và --snapshot <tên file>")
        try:
            snap = load_snapshot(args.snapshot)
        except ConfigError as e:
            sys.exit(str(e))
        if snap.get("device") != args.only:
            sys.exit("Snapshot này không thuộc AP đã chọn")
        if cfg["mode"] == "real" and any(e.get("sec") == "wpa2-psk" for e in snap["state"].values()):
            sys.exit("Chế độ real không khôi phục được SSID WPA2 vì snapshot không lưu mật khẩu")
        results = run_all(devices, cfg, password, args.dry_run, False, None,
                          {args.only: snap["state"]}, "restore", args.workers)
        print_results(results)
        sys.exit(0 if all(r["ok"] for r in results) else 1)

    results = run_all(devices, cfg, password, args.dry_run, args.backup, None, None, "cli", args.workers)
    print_results(results)
    sys.exit(0 if all(r["ok"] for r in results) else 1)


if __name__ == "__main__":
    main()
