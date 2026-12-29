"""Mạng AP giả lập (không cần máy ảo) để kiểm thử và để demo dự phòng.

Mô phỏng đủ các lệnh RouterOS mà ssid_manager.py dùng, kể cả các lỗi thật đã gặp:
cổng không tồn tại (ví dụ ether2 trên VM chỉ có 1 card) và "lệnh lỗi" bật tắt bằng tay.
"""
import re

KV = re.compile(r'([A-Za-z][\w-]*)=("([^"]*)"|\S+)')


def parse_kv(text):
    out = {}
    for m in KV.finditer(text):
        out[m.group(1)] = m.group(3) if m.group(3) is not None else m.group(2)
    return out


class FakeRouter:
    def __init__(self, name, host, ports=("ether1",)):
        self.name, self.host, self.ports = name, host, list(ports)
        self.bridges = {}      # tên -> comment
        self.vlans = {}        # tên -> {vlan_id, interface, comment}
        self.bridge_ports = []  # (bridge, interface)
        self.exports = []
        self.online = True
        self.fail_vlan = False  # True: mọi lệnh "vlan add" đều lỗi (để demo rollback)

    def add_ssid(self, name, vlan, sec):
        c = f"SSID={name}|vlan={vlan}|sec={sec}"
        self.bridges[f"br-{name}"] = c
        self.vlans[f"vl-{name}"] = {"vlan_id": vlan, "interface": self.ports[0], "comment": c, "disabled": False}
        self.bridge_ports.append((f"br-{name}", f"vl-{name}"))

    def run(self, cmd):
        c = cmd.strip()
        kv = parse_kv(c)
        if c.startswith("/interface bridge port add "):
            self.bridge_ports.append((kv.get("bridge"), kv.get("interface")))
            return ""
        if c.startswith("/interface bridge port remove "):
            m = re.search(r"bridge=(\S+?)\]", c)
            self.bridge_ports = [p for p in self.bridge_ports if not m or p[0] != m.group(1)]
            return ""
        if c.startswith("/interface bridge add "):
            if kv.get("name") in self.bridges:
                return "failure: already have interface with such name"
            self.bridges[kv["name"]] = kv.get("comment", "")
            return ""
        if c.startswith("/interface vlan add "):
            if self.fail_vlan:
                return "failure: lỗi giả lập khi tạo VLAN"
            if kv.get("interface") not in self.ports:
                return "input does not match any value of interface"
            if kv.get("name") in self.vlans:
                return "failure: already have interface with such name"
            self.vlans[kv["name"]] = {"vlan_id": int(kv["vlan-id"]), "interface": kv["interface"],
                                      "comment": kv.get("comment", ""), "disabled": False}
            return ""
        m = re.match(r"/interface (bridge|vlan) remove \[find name=(\S+?)\]", c)
        if m:
            (self.bridges if m.group(1) == "bridge" else self.vlans).pop(m.group(2), None)
            return ""
        m = re.match(r"/interface vlan (enable|disable) \[find name=(\S+?)\]", c)
        if m:
            v = self.vlans.get(m.group(2))
            if v:
                v["disabled"] = m.group(1) == "disable"
            return ""
        m = re.match(r"/interface bridge set \[find name=(\S+?)\]", c)
        if m:
            if m.group(1) in self.bridges:
                self.bridges[m.group(1)] = kv.get("comment", "")
            return ""
        m = re.match(r"/interface vlan set \[find name=(\S+?)\]", c)
        if m:
            v = self.vlans.get(m.group(1))
            if v:
                v["vlan_id"] = int(kv["vlan-id"])
                v["comment"] = kv.get("comment", "")
            return ""
        if c.startswith("/interface bridge print terse"):
            rows = [f"{i} name={n} mtu=auto comment={cm}"
                    for i, (n, cm) in enumerate(self.bridges.items()) if "SSID=" in cm]
            return "\n".join(rows)
        if c.startswith("/interface vlan print terse"):
            rows = [f"{i} {'X ' if v.get('disabled') else ''}name={n} vlan-id={v['vlan_id']} interface={v['interface']} comment={v['comment']}"
                    for i, (n, v) in enumerate(self.vlans.items()) if "SSID=" in v["comment"]]
            return "\n".join(rows)
        if c.startswith("/export file="):
            self.exports.append(kv.get("file"))
            return ""
        return "bad command name"


class FakeConn:
    def __init__(self, router):
        self.router = router

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def send_command(self, cmd, **kw):
        if not self.router.online:
            raise OSError("Socket is closed")
        return self.router.run(cmd)


class FakeNetwork:
    def __init__(self):
        self.routers = {}  # host -> FakeRouter

    def add(self, name, host, ports=("ether1",)):
        self.routers[host] = FakeRouter(name, host, ports)
        return self.routers[host]

    def by_name(self, name):
        return next((r for r in self.routers.values() if r.name == name), None)

    def is_online(self, host):
        r = self.routers.get(host)
        return bool(r and r.online)

    def ConnectHandler(self, **kw):  # thay cho netmiko.ConnectHandler
        r = self.routers.get(kw.get("host"))
        if not r or not r.online:
            raise OSError(f"TCP connection to device failed ({kw.get('host')})")
        return FakeConn(r)


def make_demo_network():
    """AP1, AP2 đã có sẵn 2 SSID; AP3 (192.168.1.203) còn trống để demo 'thêm AP mới'."""
    net = FakeNetwork()
    for name, host in (("AP1", "192.168.1.201"), ("AP2", "192.168.1.202")):
        r = net.add(name, host)
        r.add_ssid("CORP-WIFI", 10, "wpa2-psk")
        r.add_ssid("GUEST-WIFI", 20, "open")
    net.add("AP3", "192.168.1.203")
    return net
