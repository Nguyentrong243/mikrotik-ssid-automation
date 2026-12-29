"use strict";
const TOKEN = document.querySelector("meta[name=token]").content;
const MOCK = document.body.dataset.mock === "1";
const $ = (id) => document.getElementById(id);

const ST = { devices: [], matrix: {}, desired: {}, mode: "", busy: false };

/* ---------- tiện ích ---------- */
async function api(path, method = "GET", body) {
  const r = await fetch(path, {
    method,
    headers: { "Content-Type": "application/json", "X-Token": TOKEN },
    body: body ? JSON.stringify(body) : undefined,
  });
  const j = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(j.error || r.statusText);
  return j;
}

// Tạo phần tử DOM; chỉ dùng textContent nên dữ liệu từ thiết bị không thể chèn HTML
function h(tag, props = {}, ...kids) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (k === "class") e.className = v;
    else if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
    else if (v === true) e.setAttribute(k, "");
    else if (v !== false && v != null) e.setAttribute(k, v);
  }
  for (const c of kids.flat()) {
    if (c == null || c === false) continue;
    e.append(c.nodeType ? c : document.createTextNode(String(c)));
  }
  return e;
}
const clear = (e) => { while (e.firstChild) e.removeChild(e.firstChild); return e; };
const isDry = () => $("dry").checked;
const fail = (e) => { alert(e.message || e); };

/* ---------- thiết bị ---------- */
function renderDevices() {
  const box = clear($("devices"));
  for (const d of ST.devices) {
    const count = d.count != null ? `${d.count} SSID` : "";
    box.append(h("div", { class: "dev" },
      h("div", { class: "name" }, h("span", { class: "dot " + (d.online ? "on" : "off") }), d.name),
      h("div", { class: "muted small" }, d.host + (count ? " · " + count : "")),
      d.error ? h("div", { class: "small", style: "color:#9B1C1C" }, d.error) : null,
      h("div", { class: "acts" },
        h("button", { class: "btn small", onclick: () => syncDevice(d.name), disabled: ST.busy }, "Đồng bộ AP này"),
        h("button", { class: "btn small danger", onclick: () => removeDevice(d.name) }, "Bỏ khỏi danh sách"))));
  }
  if (!ST.devices.length) box.append(h("p", { class: "muted" }, "Chưa có AP nào. Thêm AP ở bên dưới."));
}

async function syncDevice(name) {
  try { watch((await api("/api/apply", "POST", { only: name, dry_run: isDry() })).job); } catch (e) { fail(e); }
}
async function removeDevice(name) {
  if (!confirm(`Bỏ ${name} khỏi danh sách quản lý? (Cấu hình đang có trên AP không bị xóa)`)) return;
  try { await api("/api/devices/" + encodeURIComponent(name), "DELETE"); await loadState(); } catch (e) { fail(e); }
}

/* ---------- ma trận ---------- */
function entryChip(e, dev) {
  if (!dev.online) return h("span", { class: "chip off" }, "offline");
  if (!e) return h("span", { class: "chip none" }, "—");
  if (e.partial) return h("span", { class: "chip warn" }, `dở dang · VLAN ${e.vlan}`);
  if (e.enabled === false) return h("span", { class: "chip dis" }, `tắt · VLAN ${e.vlan}`);
  return h("span", { class: "chip ok" }, `VLAN ${e.vlan} · ${e.sec}`);
}

function consistency(name) {
  const live = ST.devices.filter((d) => d.online);
  const vals = live.map((d) => ST.matrix[name]?.[d.name]);
  if (vals.some((v) => v && v.partial)) return { ok: false, text: "Có AP bị dở dang" };
  if (vals.some((v) => !v)) return { ok: false, text: "Thiếu trên một số AP" };
  const first = vals[0];
  if (first && vals.some((v) => v.vlan !== first.vlan || v.sec !== first.sec || (v.enabled !== false) !== (first.enabled !== false))) return { ok: false, text: "Khác nhau giữa các AP" };
  return { ok: true, text: first && first.enabled === false ? "Đồng nhất (đang tắt)" : "Đồng nhất" };
}

function renderMatrix() {
  const t = clear($("matrix"));
  const names = [...new Set([...Object.keys(ST.matrix), ...Object.keys(ST.desired).filter((n) => ST.desired[n].action !== "delete")])].sort();
  t.append(h("tr", {}, h("th", {}, "SSID"), ...ST.devices.map((d) => h("th", {}, d.name)), h("th", {}, "Trạng thái"), h("th", {}, "")));
  for (const n of names) {
    const c = consistency(n);
    t.append(h("tr", {},
      h("td", {}, h("b", {}, n)),
      ...ST.devices.map((d) => h("td", {}, entryChip(ST.matrix[n]?.[d.name], d))),
      h("td", {}, h("span", { class: "chip " + (c.ok ? "ok" : "warn") }, c.text)),
      h("td", { class: "acts" },
        h("button", { class: "btn small", onclick: () => editSsid(n) }, "Sửa"),
        h("button", { class: "btn small", onclick: () => toggleSsid(n, allDisabled(n)), disabled: ST.busy }, allDisabled(n) ? "Bật" : "Tắt"),
        c.ok ? null : h("button", { class: "btn small primary", onclick: () => syncSsid(n), disabled: ST.busy }, "Đồng bộ"),
        h("button", { class: "btn small danger", onclick: () => deleteSsid(n), disabled: ST.busy }, "Xóa"))));
  }
  if (!names.length) t.append(h("tr", {}, h("td", { colspan: 99, class: "muted" }, "Chưa có SSID nào trên các AP.")));
}

function allDisabled(n) {
  const vals = Object.values(ST.matrix[n] || {}).filter((v) => !v.partial);
  return vals.length > 0 && vals.every((v) => v.enabled === false);
}
async function toggleSsid(n, enable) {
  try { watch((await api("/api/ssid/toggle", "POST", { name: n, enable, dry_run: isDry() })).job); } catch (e) { fail(e); }
}

// Giá trị chuẩn của một SSID: ưu tiên config.yaml, nếu không có thì lấy giá trị đa số trên các AP
function targetOf(n) {
  const d = ST.desired[n];
  if (d && d.action !== "delete" && d.vlan) return { vlan: d.vlan, security: d.security };
  const cnt = {};
  for (const v of Object.values(ST.matrix[n] || {})) if (!v.partial) cnt[`${v.vlan}|${v.sec}`] = (cnt[`${v.vlan}|${v.sec}`] || 0) + 1;
  const best = Object.entries(cnt).sort((a, b) => b[1] - a[1])[0];
  if (!best) return null;
  const [vlan, security] = best[0].split("|");
  return { vlan: Number(vlan), security };
}

async function syncSsid(n) {
  const t = targetOf(n);
  if (!t) return alert("Không xác định được cấu hình chuẩn. Dùng nút Sửa để nhập lại.");
  if (t.security === "wpa2-psk" && !ST.desired[n]?.has_passphrase) { editSsid(n); return alert("SSID dùng WPA2 nhưng chưa lưu mật khẩu. Hãy nhập mật khẩu rồi bấm Áp dụng."); }
  try { watch((await api("/api/ssid", "POST", { name: n, ...t, dry_run: isDry() })).job); } catch (e) { fail(e); }
}
async function deleteSsid(n) {
  if (!confirm(`Xóa SSID ${n} khỏi tất cả AP và khỏi config.yaml?`)) return;
  try { watch((await api("/api/ssid/delete", "POST", { name: n, dry_run: isDry() })).job); } catch (e) { fail(e); }
}

/* ---------- form SSID ---------- */
function editSsid(n) {
  const t = targetOf(n) || {};
  $("fName").value = n; $("fVlan").value = t.vlan || ""; $("fSec").value = t.security || "open";
  $("fPass").value = ""; togglePass();
  $("formTitle").textContent = "Sửa SSID " + n;
  $("fVlan").focus();
  $("ssidForm").scrollIntoView({ behavior: "smooth", block: "center" });
}
// Chỉ ở chế độ mô phỏng: mỗi SSID là một VLAN trên cùng cổng nên hai SSID không được trùng số VLAN
function vlanOwner(vlan, self) {
  if (ST.mode !== "simulate" || !vlan) return null;
  for (const [n, d] of Object.entries(ST.desired)) if (n !== self && d.action !== "delete" && d.vlan === vlan) return n;
  for (const [n, aps] of Object.entries(ST.matrix)) if (n !== self && Object.values(aps).some((v) => v.vlan === vlan)) return n;
  return null;
}
function vlanMessage(vlan, self) {
  const o = vlanOwner(vlan, self);
  return o ? `VLAN ${vlan} đã được SSID ${o} dùng. Mỗi SSID phải dùng một VLAN khác nhau.` : "";
}
function checkVlanField() {
  const msg = vlanMessage(Number($("fVlan").value), $("fName").value.trim());
  $("vlanWarn").hidden = !msg; $("vlanWarn").textContent = msg;
  $("fVlan").classList.toggle("bad", !!msg);
  return msg;
}
$("fVlan").addEventListener("input", checkVlanField);
$("fName").addEventListener("input", checkVlanField);

function togglePass() { $("passRow").hidden = $("fSec").value !== "wpa2-psk"; }
$("fSec").addEventListener("change", togglePass);
$("fReset").addEventListener("click", () => { $("ssidForm").reset(); togglePass(); checkVlanField(); $("formTitle").textContent = "Thêm / sửa SSID"; });
$("ssidForm").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  const bad = checkVlanField();
  if (bad) return fail(bad + " Chưa có lệnh nào được gửi tới AP.");
  try {
    const job = (await api("/api/ssid", "POST", {
      name: $("fName").value.trim(), vlan: Number($("fVlan").value), security: $("fSec").value,
      passphrase: $("fPass").value, dry_run: isDry(),
    })).job;
    $("fPass").value = "";
    watch(job);
  } catch (e) { fail(e); }
});

/* ---------- thêm AP, mật khẩu, toàn bộ ---------- */
$("addDev").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  try {
    await api("/api/devices", "POST", { name: $("devName").value.trim(), host: $("devHost").value.trim() });
    $("addDev").reset(); await loadState();
  } catch (e) { fail(e); }
});
$("applyAll").addEventListener("click", async () => {
  try { watch((await api("/api/apply", "POST", { dry_run: isDry(), backup: $("backup").checked })).job); } catch (e) { fail(e); }
});
$("pwSave").addEventListener("click", async () => {
  try { await api("/api/password", "POST", { password: $("pw").value }); $("pw").value = ""; $("pwOk").hidden = false; await loadState(); } catch (e) { fail(e); }
});
$("refresh").addEventListener("click", () => loadState());
$("exportXlsx").addEventListener("click", async () => {
  const btn = $("exportXlsx"); btn.disabled = true; btn.textContent = "Đang tạo báo cáo...";
  try {
    const r = await fetch("/api/report.xlsx");
    if (!r.ok) throw new Error((await r.json().catch(() => ({}))).error || r.statusText);
    const url = URL.createObjectURL(await r.blob());
    const a = h("a", { href: url, download: "bao-cao-ssid.xlsx" });
    document.body.append(a); a.click(); a.remove(); URL.revokeObjectURL(url);
  } catch (e) { fail(e); }
  btn.disabled = false; btn.textContent = "Xuất báo cáo Excel";
});

/* ---------- tác vụ + nhật ký ---------- */
let polling = null;
function setBusy(b) {
  ST.busy = b;
  document.querySelectorAll(".btn.primary, .btn.danger, #applyAll").forEach((x) => { if (x.tagName === "BUTTON") x.disabled = b; });
}
function watch(jobId) {
  setBusy(true);
  $("log").textContent = "Đang chạy...";
  clear($("results"));
  clearInterval(polling);
  polling = setInterval(async () => {
    try {
      const j = await api("/api/jobs/" + jobId);
      $("jobState").textContent = j.title + (j.status === "running" ? " · đang chạy" : " · xong");
      $("log").textContent = j.log.join("\n") || "Đang chạy...";
      $("log").scrollTop = $("log").scrollHeight;
      if (j.status === "done") {
        clearInterval(polling);
        renderResults(j.results);
        setBusy(false);
        await Promise.all([loadState(), loadHistory(), loadSnaps()]);
      }
    } catch (e) { clearInterval(polling); setBusy(false); fail(e); }
  }, 600);
}
function renderResults(results) {
  const box = clear($("results"));
  for (const r of results || []) {
    box.append(h("div", { class: "res" },
      h("b", {}, r.device), h("span", { class: "chip " + (r.ok ? "ok" : "bad") }, r.ok ? "THÀNH CÔNG" : "CÓ LỖI"),
      h("ul", {}, r.details.map((d) => h("li", {}, d)))));
  }
}

/* ---------- tải trạng thái ---------- */
async function loadState() {
  $("checked").textContent = "đang đọc AP...";
  try {
    const s = await api("/api/state");
    Object.assign(ST, { devices: s.devices, matrix: s.matrix, desired: s.desired, mode: s.mode });
    $("checked").textContent = "cập nhật lúc " + s.checked_at;
    $("modeBadge").textContent = s.mode === "simulate" ? "MÔ PHỎNG (VLAN + BRIDGE)" : "WIRELESS THẬT";
  } catch (e) {
    $("checked").textContent = e.message;
    try { ST.devices = (await api("/api/status")).devices; } catch (_) { /* bỏ qua */ }
  }
  renderDevices(); renderMatrix();
  const dl = clear($("ssidList"));
  for (const n of Object.keys(ST.matrix).sort()) dl.append(h("option", { value: n }));
}

async function pollStatus() {
  try {
    const s = await api("/api/status");
    for (const d of s.devices) { const x = ST.devices.find((y) => y.name === d.name); if (x) x.online = d.online; }
    renderDevices();
    if (s.running && !ST.busy) watch(s.running);   // tác vụ do lịch tự chạy: hiện nhật ký và làm mới ma trận khi xong
  } catch (_) { /* bỏ qua */ }
}

/* ---------- lịch sử ---------- */
const STATUS_CLASS = { ok: "ok", skipped: "none", rollback: "bad", error: "bad" };
const ACTION_TEXT = { create: "tạo", update: "cập nhật", delete: "xóa", repair: "sửa dở dang", enable: "bật", disable: "tắt", connect: "kết nối" };
const STATUS_TEXT = { ok: "thành công", skipped: "bỏ qua", rollback: "lỗi + rollback", error: "lỗi kết nối" };
async function loadHistory() {
  const rows = await api("/api/history?limit=100");
  const pane = clear($("tab-history"));
  if (!rows.length) return pane.append(h("p", { class: "muted" }, "Chưa có thay đổi nào."));
  pane.append(h("div", { class: "table-wrap" }, h("table", {},
    h("tr", {}, ["Thời gian", "Nguồn", "AP", "SSID", "Việc", "Kết quả", "Chi tiết"].map((x) => h("th", {}, x))),
    rows.map((r) => h("tr", {},
      h("td", {}, r.time.replace("T", " ")), h("td", {}, r.source), h("td", {}, r.device), h("td", {}, r.ssid),
      h("td", {}, ACTION_TEXT[r.action] || r.action), h("td", {}, h("span", { class: "chip " + (STATUS_CLASS[r.status] || "none") }, STATUS_TEXT[r.status] || r.status)),
      h("td", { style: "white-space:normal;max-width:420px" }, r.detail))))));
}

/* ---------- snapshot ---------- */
async function loadSnaps() {
  const rows = await api("/api/snapshots");
  const pane = clear($("tab-snaps"));
  pane.append(h("p", { class: "muted small" }, "Mỗi lần có thay đổi, chương trình tự chụp trạng thái SSID của từng AP trước khi đổi. Khôi phục sẽ đưa AP về đúng trạng thái đó (và cũng tự chụp lại trạng thái hiện tại)."));
  if (!rows.length) return pane.append(h("p", { class: "muted" }, "Chưa có snapshot nào."));
  pane.append(h("div", { class: "table-wrap" }, h("table", {},
    h("tr", {}, ["Thời gian", "AP", "SSID tại thời điểm đó", ""].map((x) => h("th", {}, x))),
    rows.slice(0, 40).map((s) => h("tr", {},
      h("td", {}, s.time.replace("T", " ")), h("td", {}, s.device), h("td", {}, s.ssids.join(", ") || "(trống)"),
      h("td", {}, h("button", { class: "btn small", disabled: ST.busy, onclick: () => restore(s) }, "Khôi phục")))))));
}
async function restore(s) {
  if (!isDry() && !confirm(`Đưa ${s.device} về trạng thái lúc ${s.time.replace("T", " ")} (${s.ssids.join(", ") || "trống"})?`)) return;
  try { watch((await api("/api/restore", "POST", { snapshot: s.file, dry_run: isDry() })).job); } catch (e) { fail(e); }
}

/* ---------- lịch bật / tắt ---------- */
const DAYS = ["T2", "T3", "T4", "T5", "T6", "T7", "CN"];
const DAYS_FULL = ["Thứ 2", "Thứ 3", "Thứ 4", "Thứ 5", "Thứ 6", "Thứ 7", "Chủ nhật"];
function buildDayBoxes() {
  const box = clear($("sDays"));
  DAYS.forEach((d, i) => box.append(h("label", {}, h("input", { type: "checkbox", value: i, checked: i < 5 }), d)));
}
const setDays = (n) => document.querySelectorAll("#sDays input").forEach((c) => { c.checked = Number(c.value) < n; });
$("dWork").addEventListener("click", () => setDays(5));
$("dAll").addEventListener("click", () => setDays(7));
$("schedForm").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  const days = [...document.querySelectorAll("#sDays input:checked")].map((c) => Number(c.value));
  try {
    await api("/api/schedules", "POST", { ssid: $("sSsid").value.trim(), on: $("sOn").value, off: $("sOff").value, days });
    await loadSchedules();
  } catch (e) { fail(e); }
});
async function loadSchedules() {
  const j = await api("/api/schedules");
  $("schedNow").textContent = "Bây giờ: " + j.now;
  const t = clear($("schedTable"));
  if (!j.rules.length) return t.append(h("tr", {}, h("td", { class: "muted" }, "Chưa có lịch nào.")));
  t.append(h("tr", {}, ["SSID", "Bật - Tắt", "Các ngày", "Tiếp theo", "Hoạt động", ""].map((x) => h("th", {}, x))));
  for (const r of j.rules) {
    const days = r.days.length === 7 ? "Mọi ngày" : (r.days.join() === "0,1,2,3,4" ? "Thứ 2 - Thứ 6" : r.days.map((d) => DAYS_FULL[d]).join(", "));
    t.append(h("tr", {},
      h("td", {}, h("b", {}, r.ssid)), h("td", {}, `${r.on} - ${r.off}`), h("td", {}, days),
      h("td", {}, r.next),
      h("td", {}, h("input", { type: "checkbox", checked: r.active, onchange: async (e) => { try { await api(`/api/schedules/${r.id}/active`, "POST", { active: e.target.checked }); } catch (x) { fail(x); } loadSchedules(); } })),
      h("td", {}, h("button", { class: "btn small danger", onclick: async () => { if (confirm(`Xóa lịch của ${r.ssid}?`)) { await api("/api/schedules/" + r.id, "DELETE"); loadSchedules(); } } }, "Xóa"))));
  }
}

/* ---------- tab ---------- */
document.querySelectorAll(".tab").forEach((b) => b.addEventListener("click", () => {
  document.querySelectorAll(".tab").forEach((x) => x.classList.toggle("on", x === b));
  document.querySelectorAll(".pane").forEach((p) => { p.hidden = p.id !== "tab-" + b.dataset.tab; });
  if (b.dataset.tab === "mock") loadMock();
}));

/* ---------- giả lập lỗi (chỉ --mock) ---------- */
async function loadMock() {
  const pane = $("tab-mock");
  if (!pane) return;
  const rows = await api("/api/mock");
  clear(pane).append(
    h("p", { class: "muted small" }, "Dùng để demo cách chương trình xử lý sự cố: tắt một AP, hoặc làm lệnh tạo VLAN bị lỗi để xem rollback tự dọn."),
    h("table", {}, h("tr", {}, ["AP", "Tắt AP (offline)", "Lệnh tạo VLAN bị lỗi"].map((x) => h("th", {}, x))),
      rows.map((r) => h("tr", {}, h("td", {}, r.name),
        h("td", {}, h("input", { type: "checkbox", checked: r.offline, onchange: async (e) => { await api("/api/mock/offline", "POST", { name: r.name, on: e.target.checked }); pollStatus(); } })),
        h("td", {}, h("input", { type: "checkbox", checked: r.failvlan, onchange: (e) => api("/api/mock/failvlan", "POST", { name: r.name, on: e.target.checked }) }))))));
}

/* ---------- khởi động ---------- */
(async function init() {
  try {
    const m = await api("/api/meta");
    if (m.mock) $("pwBox").hidden = true;
    else if (m.has_password) $("pwOk").hidden = false;
  } catch (_) { /* bỏ qua */ }
  buildDayBoxes();
  await Promise.all([loadState(), loadHistory(), loadSnaps(), loadSchedules()]);
  setInterval(pollStatus, 8000);
  setInterval(() => loadSchedules().catch(() => {}), 20000);
})();
