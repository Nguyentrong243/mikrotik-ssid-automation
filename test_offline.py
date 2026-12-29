"""Kiểm thử không cần máy ảo: python -m unittest test_offline -v"""
import os
import shutil
import tempfile
import unittest

from datetime import datetime

import fake_router
import report
import scheduler
import ssid_manager as core

CFG = {"mode": "simulate", "trunk_interface": "ether1", "devices": [], "ssids": []}


def ssid(name, vlan=10, security="open", action="create", passphrase=None):
    s = {"name": name, "vlan": vlan, "security": security, "action": action}
    if passphrase:
        s["passphrase"] = passphrase
    return s


class CoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        core.HISTORY_FILE = os.path.join(self.tmp, "history.jsonl")
        core.SNAP_DIR = os.path.join(self.tmp, "snapshots")
        self.net = fake_router.FakeNetwork()
        self.r1 = self.net.add("AP1", "10.0.0.1")
        self.r2 = self.net.add("AP2", "10.0.0.2")
        core.ConnectHandler = self.net.ConnectHandler
        self.devs = [{"name": "AP1", "host": "10.0.0.1", "device_type": "x", "username": "a"},
                     {"name": "AP2", "host": "10.0.0.2", "device_type": "x", "username": "a"}]

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_all(self, ssids, **kw):
        return core.run_all(self.devs, CFG, "pw", ssids=ssids, **kw)

    def test_create_on_all_aps_and_verified(self):
        res = self.run_all([ssid("CORP", 10, "wpa2-psk", passphrase="Matkhau123")])
        self.assertTrue(all(r["ok"] for r in res))
        for r in (self.r1, self.r2):
            self.assertIn("br-CORP", r.bridges)
            self.assertEqual(r.vlans["vl-CORP"]["vlan_id"], 10)

    def test_rerun_is_idempotent(self):
        self.run_all([ssid("G", 20)])
        res = self.run_all([ssid("G", 20)])
        self.assertTrue(all(r["ok"] and r["changes"] == 0 for r in res))
        self.assertEqual(len(self.r1.bridges), 1)

    def test_update_vlan_then_delete(self):
        self.run_all([ssid("G", 20)])
        res = self.run_all([ssid("G", 30, action="update")])
        self.assertTrue(all(r["ok"] for r in res))
        self.assertEqual(self.r1.vlans["vl-G"]["vlan_id"], 30)
        res = self.run_all([{"name": "G", "action": "delete"}])
        self.assertTrue(all(r["ok"] for r in res))
        self.assertFalse(self.r1.bridges or self.r1.vlans or self.r1.bridge_ports)

    def test_failure_rolls_back_partial_ssid(self):
        self.r1.fail_vlan = True
        res = self.run_all([ssid("G", 20)])
        by = {r["device"]: r for r in res}
        self.assertFalse(by["AP1"]["ok"])
        self.assertTrue(by["AP2"]["ok"])           # AP khác không bị ảnh hưởng
        self.assertEqual(self.r1.bridges, {})       # bridge tạo dở đã được dọn
        self.assertIn("rollback", " ".join(by["AP1"]["details"]))
        statuses = [h["status"] for h in core.read_history()]
        self.assertIn("rollback", statuses)

    def test_wrong_trunk_port_is_rolled_back(self):
        cfg = dict(CFG, trunk_interface="ether2")   # lỗi thật đã gặp trên VM chỉ có ether1
        res = core.run_all(self.devs, cfg, "pw", ssids=[ssid("G", 20)])
        self.assertFalse(any(r["ok"] for r in res))
        self.assertEqual(self.r1.bridges, {})

    def test_partial_ssid_is_detected_and_repaired(self):
        self.r1.bridges["br-G"] = "SSID=G|vlan=20|sec=open"   # có bridge, thiếu VLAN
        st = core.fetch_state(self.devs[0], CFG, "pw")["state"]
        self.assertTrue(st["G"]["partial"])
        res = self.run_all([ssid("G", 20)])
        self.assertTrue(all(r["ok"] for r in res))
        self.assertIn("vl-G", self.r1.vlans)

    def test_offline_ap_reported_others_continue(self):
        self.r2.online = False
        res = self.run_all([ssid("G", 20)])
        by = {r["device"]: r for r in res}
        self.assertTrue(by["AP1"]["ok"])
        self.assertFalse(by["AP2"]["ok"])

    def test_snapshot_taken_and_restore(self):
        self.run_all([ssid("A", 11)])
        self.run_all([ssid("B", 12)])
        snaps = core.list_snapshots("AP1")
        self.assertEqual(len(snaps), 2)
        before_b = [s for s in snaps if s["ssids"] == ["A"]][0]     # chụp trước khi thêm B
        snap = core.load_snapshot(before_b["file"])
        res = core.run_all([self.devs[0]], CFG, "pw", target_for={"AP1": snap["state"]}, source="restore")
        self.assertTrue(res[0]["ok"])
        self.assertEqual(sorted(n[3:] for n in self.r1.bridges), ["A"])

    def test_dry_run_changes_nothing(self):
        res = self.run_all([ssid("G", 20)], dry=True)
        self.assertTrue(all(r["ok"] for r in res))
        self.assertEqual(self.r1.bridges, {})
        self.assertEqual(core.list_snapshots(), [])

    def test_validation(self):
        bad = [ssid("TENQUADAIKHONGHOPLE"), ssid("ok", 5000), ssid("ok", 10, "wep"),
               ssid("ok", 10, "wpa2-psk", passphrase="short"),
               ssid("ok", 10, "wpa2-psk", passphrase='abcdefgh" ; /system reset'),
               ssid("ok", 10, "wpa2-psk", passphrase="abcdefgh$(x)")]
        for s in bad:
            with self.assertRaises(core.ConfigError, msg=str(s)):
                core.validate_ssid(s)
        core.validate_ssid(ssid("CORP-WIFI", 10, "wpa2-psk", passphrase="MatKhau@123"))

    def test_duplicate_vlan_is_rejected_before_any_command(self):
        existing = [ssid("GUEST-WIFI", 20)]
        with self.assertRaises(core.ConfigError) as cm:
            core.check_vlan_unique(ssid("STAFF-WIFI", 20, action="update"), existing)
        self.assertIn("GUEST-WIFI", str(cm.exception))
        core.check_vlan_unique(ssid("STAFF-WIFI", 30, action="update"), existing)      # VLAN khác: được
        core.check_vlan_unique(ssid("GUEST-WIFI", 20, action="update"), existing)      # sửa chính nó: được
        core.check_vlan_unique(ssid("STAFF-WIFI", 20), [dict(existing[0], action="delete")])  # SSID kia đang bị xóa
        core.check_vlan_unique(ssid("STAFF-WIFI", 20), existing, mode="real")          # chế độ real: cho phép
        with self.assertRaises(core.ConfigError):
            core.check_config_vlans(dict(CFG, ssids=[ssid("A", 20), ssid("B", 20)]))
        core.check_config_vlans(dict(CFG, ssids=[ssid("A", 20), ssid("B", 30)]))

    def test_snapshot_name_traversal_rejected(self):
        for bad in ("../x.json", "a/b.json", "x.txt"):
            with self.assertRaises(core.ConfigError):
                core.load_snapshot(bad)

    def test_toggle_disables_and_enables_ssid(self):
        self.run_all([ssid("G", 20)])
        res = core.toggle_ssid(self.devs, CFG, "pw", "G", False, source="schedule")
        self.assertTrue(all(r["ok"] and r["changes"] == 1 for r in res))
        self.assertTrue(self.r1.vlans["vl-G"]["disabled"] and self.r2.vlans["vl-G"]["disabled"])
        st = core.fetch_state(self.devs[0], CFG, "pw")["state"]["G"]
        self.assertFalse(st["enabled"])
        self.assertFalse(st["partial"])
        # tắt lần nữa thì bỏ qua; chạy lại apply không làm SSID đang tắt bật lại
        res = core.toggle_ssid(self.devs, CFG, "pw", "G", False)
        self.assertTrue(all(r["changes"] == 0 for r in res))
        self.run_all([ssid("G", 20)])
        self.assertTrue(self.r1.vlans["vl-G"]["disabled"])
        res = core.toggle_ssid(self.devs, CFG, "pw", "G", True)
        self.assertTrue(all(r["ok"] for r in res))
        self.assertFalse(self.r1.vlans["vl-G"]["disabled"])
        self.assertIn("enable", [h["action"] for h in core.read_history()])

    def test_toggle_missing_ssid_and_offline_ap(self):
        self.r2.online = False
        res = core.toggle_ssid(self.devs, CFG, "pw", "NOPE", False)
        by = {r["device"]: r for r in res}
        self.assertTrue(by["AP1"]["ok"] and by["AP1"]["changes"] == 0)
        self.assertFalse(by["AP2"]["ok"])

    def test_toggle_dry_run_changes_nothing(self):
        self.run_all([ssid("G", 20)])
        core.toggle_ssid(self.devs, CFG, "pw", "G", False, dry=True)
        self.assertFalse(self.r1.vlans["vl-G"]["disabled"])


class ScheduleTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        scheduler.SCHED_FILE = os.path.join(self.tmp, "schedules.json")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def rule(self, **kw):
        d = {"ssid": "GUEST-WIFI", "on": "07:30", "off": "17:30", "days": [0, 1, 2, 3, 4]}
        d.update(kw)
        return d

    def test_validation(self):
        for bad in (self.rule(on="25:00"), self.rule(on="18:00"), self.rule(days=[]), self.rule(days=[7]),
                    self.rule(ssid="tên sai"), self.rule(off="7:30")):
            with self.assertRaises(core.ConfigError, msg=str(bad)):
                scheduler.validate_rule(bad)
        scheduler.validate_rule(self.rule())

    def test_should_be_on_and_next_event(self):
        r = scheduler.validate_rule(self.rule())
        mon = datetime(2026, 11, 30, 9, 0)           # thứ Hai
        self.assertTrue(scheduler.should_be_on(r, mon))
        self.assertFalse(scheduler.should_be_on(r, datetime(2026, 11, 30, 18, 0)))
        self.assertFalse(scheduler.should_be_on(r, datetime(2026, 12, 5, 9, 0)))   # thứ Bảy
        t, enable = scheduler.next_event(r, mon)
        self.assertEqual((t, enable), (datetime(2026, 11, 30, 17, 30), False))
        t, enable = scheduler.next_event(r, datetime(2026, 12, 4, 18, 0))          # thứ Sáu tối -> thứ Hai
        self.assertEqual((t, enable), (datetime(2026, 12, 7, 7, 30), True))

    def test_scheduler_acts_only_on_transitions(self):
        scheduler.add_rule(self.rule())
        calls = []
        sch = scheduler.Scheduler(lambda r, on: calls.append(on) or True)
        sch.tick(datetime(2026, 11, 30, 7, 0))       # lần đầu thấy lịch: chưa làm gì
        sch.tick(datetime(2026, 11, 30, 7, 20))
        self.assertEqual(calls, [])
        sch.tick(datetime(2026, 11, 30, 7, 30))      # tới giờ bật
        sch.tick(datetime(2026, 11, 30, 12, 0))
        sch.tick(datetime(2026, 11, 30, 17, 30))     # tới giờ tắt
        self.assertEqual(calls, [True, False])

    def test_busy_is_retried_and_inactive_ignored(self):
        rule = scheduler.add_rule(self.rule())
        answers = iter([False, True])
        calls = []
        sch = scheduler.Scheduler(lambda r, on: calls.append(on) or next(answers))
        sch.tick(datetime(2026, 11, 30, 7, 0))
        sch.tick(datetime(2026, 11, 30, 7, 31))      # bận -> chưa ghi nhận
        sch.tick(datetime(2026, 11, 30, 7, 32))      # thử lại thành công
        sch.tick(datetime(2026, 11, 30, 7, 33))
        self.assertEqual(calls, [True, True])
        scheduler.set_active(rule["id"], False)
        sch.tick(datetime(2026, 11, 30, 17, 31))
        self.assertEqual(calls, [True, True])


class ReportTests(unittest.TestCase):
    def test_xlsx_has_sheets_and_no_passphrase(self):
        from io import BytesIO
        from openpyxl import load_workbook
        devices = [{"name": "AP1", "host": "1.1.1.1", "online": True, "error": None, "count": 2},
                   {"name": "AP2", "host": "1.1.1.2", "online": False, "error": "timeout", "count": 0}]
        matrix = {"G": {"AP1": {"vlan": 20, "sec": "open", "partial": False, "enabled": False}},
                  "C": {"AP1": {"vlan": 10, "sec": "wpa2-psk", "partial": False, "enabled": True}}}
        state = {"devices": devices, "matrix": matrix, "desired": {"C": {"action": "create"}}}
        hist = [{"time": "2026-11-30T12:00:00", "source": "web", "device": "AP1", "ssid": "C",
                 "action": "create", "status": "ok", "detail": "tạo mới"}]
        rules = [{"id": "x", "ssid": "G", "on": "07:30", "off": "17:30", "days": [0, 1], "active": True}]
        wb = load_workbook(BytesIO(report.build_xlsx(state, hist, rules, "simulate", "ether1")))
        self.assertEqual(wb.sheetnames, ["Tổng quan", "Ma trận SSID", "Thiết bị", "Lịch sử thay đổi", "Lịch bật tắt"])
        ws = wb["Ma trận SSID"]
        self.assertEqual([c.value for c in ws[1]], ["SSID", "AP1", "AP2", "Trạng thái"])
        rows = {r[0].value: [c.value for c in r] for r in ws.iter_rows(min_row=2)}
        self.assertIn("TẮT", rows["G"][1])
        self.assertEqual(rows["C"][2], "offline")
        self.assertEqual(rows["C"][3], "Đồng nhất")


if __name__ == "__main__":
    unittest.main()
