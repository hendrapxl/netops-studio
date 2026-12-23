/* NetOps Studio v2.1 — Offline Vanilla JS SPA */
"use strict";

const state = {
  ws: { sites: [], devices: [], vlans: {}, links: [], credentials: { default_id: "", profiles: [] }, vendor_catalog: [], stats: {} },
  topologies: [],
  iconsCatalog: null,
  activeTopo: { id: "", title: "", svg: "", url: "", format: "" },
  view: { scale: 1, tx: 0, ty: 0, dragging: false, sx: 0, sy: 0 },
};

const $ = (sel) => document.querySelector(sel);
const $$ = (sel) => Array.from(document.querySelectorAll(sel));

function esc(s) {
  return String(s ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function toast(msg, kind = "ok") {
  const el = document.createElement("div");
  el.className = `toast ${kind}`;
  el.textContent = msg;
  $("#toasts").appendChild(el);
  setTimeout(() => el.remove(), 4200);
}

async function api(url, opts = {}) {
  const res = await fetch(url, {
    headers: { "Content-Type": "application/json", ...(opts.headers || {}) },
    ...opts,
  });
  const txt = await res.text();
  let data = {};
  try {
    data = txt ? JSON.parse(txt) : {};
  } catch {
    data = { error: txt || res.statusText };
  }
  if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
  return data;
}

function getAuthPayload() {
  const profile_id = $("#global-cred-select") ? $("#global-cred-select").value || "" : "";
  const u = $("#inline-user") ? $("#inline-user").value.trim() : "";
  const p = $("#inline-pass") ? $("#inline-pass").value : "";
  const s = $("#inline-secret") ? $("#inline-secret").value : "";
  const payload = {};
  if (profile_id) payload.profile_id = profile_id;
  if (u && p) payload.creds = { username: u, password: p, secret: s || p };
  return payload;
}

function readFileAsBase64(file) {
  return new Promise((resolve, reject) => {
    const fr = new FileReader();
    fr.onload = () => {
      const s = String(fr.result || "");
      resolve(s.includes(",") ? s.split(",", 2)[1] : s);
    };
    fr.onerror = reject;
    fr.readAsDataURL(file);
  });
}

function parseAdhocIps(text) {
  return String(text || "")
    .split(/[\s,;]+/)
    .map((x) => x.trim())
    .filter((x) => /^\d{1,3}(\.\d{1,3}){3}$/.test(x));
}

function openModal(title, bodyText) {
  $("#modal-title").textContent = title;
  $("#modal-body").textContent = bodyText;
  $("#modal").classList.remove("hidden");
}

function closeModal() {
  $("#modal").classList.add("hidden");
}

function switchTab(name) {
  $$(".tab").forEach((t) => t.classList.toggle("active", t.dataset.tab === name));
  $$(".tab-panel").forEach((p) => p.classList.toggle("active", p.id === `panel-${name}`));
  if (name === "topology" && state.activeTopo.svg) {
    setTimeout(fitTopoToViewport, 30);
  }
}

// ---------------------------------------------------------------------------
// Workspace Rendering
// ---------------------------------------------------------------------------
function siteOptionsHtml(includeAll = true, allLabel = "All Sites") {
  const opts = includeAll ? [`<option value="">${esc(allLabel)}</option>`] : [];
  for (const s of state.ws.sites) {
    opts.push(`<option value="${esc(s.code)}">${esc(s.name)} (${esc(s.code)})</option>`);
  }
  return opts.join("");
}

function credOptionsHtml(emptyLabel = "Auto / Default Profile") {
  const opts = [`<option value="">${esc(emptyLabel)}</option>`];
  for (const c of state.ws.credentials.profiles || []) {
    opts.push(
      `<option value="${esc(c.id)}">${esc(c.name)} (${esc(c.username)})${c.is_default ? " ★" : ""}</option>`
    );
  }
  return opts.join("");
}

function buildDriverOptionsHtml(catalog) {
  if (!catalog || !catalog.length) {
    return '<option value="cisco_ios">Cisco IOS / IOS-XE</option>';
  }
  const groups = {};
  for (const item of catalog) {
    if (!groups[item.group]) groups[item.group] = [];
    groups[item.group].push(item);
  }
  return Object.entries(groups)
    .map(
      ([grp, items]) =>
        `<optgroup label="${esc(grp)}">${items
          .map((it) => `<option value="${esc(it.driver)}">${esc(it.label)} (${esc(it.driver)})</option>`)
          .join("")}</optgroup>`
    )
    .join("");
}

function renderWorkspace(ws) {
  state.ws = ws;
  const st = ws.stats || {};
  $("#stat-sites").textContent = st.site_count ?? ws.sites.length;
  $("#stat-devices").textContent = st.device_count ?? ws.devices.length;
  $("#stat-vlans").textContent = st.vlan_count ?? 0;
  $("#stat-creds").textContent = st.credential_count ?? 0;

  $("#qs-sites").textContent = st.site_count ?? ws.sites.length;
  $("#qs-devices").textContent = st.device_count ?? ws.devices.length;
  $("#qs-creds").textContent = st.credential_count ?? 0;

  const preserve = (sel, html) => {
    const el = $(sel);
    if (!el) return;
    const prev = el.value;
    el.innerHTML = html;
    if (prev && Array.from(el.options).some((o) => o.value === prev)) el.value = prev;
  };

  // Populate grouped multi-vendor driver selects
  const drvHtml = buildDriverOptionsHtml(ws.vendor_catalog || []);
  $$("select.driver-select").forEach((el) => {
    const prev = el.value;
    el.innerHTML = drvHtml;
    if (prev && Array.from(el.options).some((o) => o.value === prev)) el.value = prev;
  });

  preserve("#global-cred-select", credOptionsHtml("Auto (Device / Site / Default)"));
  preserve("#site-cred", credOptionsHtml("Use Default Credential"));
  preserve("#imp-default-cred", credOptionsHtml("Use Default Credential"));
  preserve("#dev-cred", credOptionsHtml("Site/Default Cred"));

  preserve("#ins-site", siteOptionsHtml(true, "All Sites"));
  preserve("#topo-site", siteOptionsHtml(true, "All Sites"));
  preserve("#rep-site", siteOptionsHtml(true, "All Sites"));
  preserve("#dev-filter-site", siteOptionsHtml(true, "All Sites"));
  preserve("#bk-site-filter", siteOptionsHtml(true, "All Sites"));
  preserve("#cli-site-filter", siteOptionsHtml(true, "All Sites"));
  preserve("#imp-default-site", siteOptionsHtml(false) || '<option value="DEFAULT">DEFAULT</option>');
  preserve("#dev-site", siteOptionsHtml(false) || '<option value="DEFAULT">DEFAULT</option>');
  preserve("#vlan-filter-site", siteOptionsHtml(false) || '<option value="DEFAULT">DEFAULT</option>');

  renderInspectDeviceOptions();
  renderTopoDeviceOptions();
  renderReportDeviceOptions();
  renderCredentialsTable();
  renderSitesTable();
  renderDevicesTable();
  renderVlansTable();
  renderChecklist("#bk-checklist", $("#bk-site-filter").value);
  renderChecklist("#cli-checklist", $("#cli-site-filter").value);
}

function renderInspectDeviceOptions() {
  const sc = $("#ins-site").value;
  const devs = state.ws.devices.filter((d) => !sc || d.site_code === sc);
  const el = $("#ins-device");
  const prev = el.value;
  el.innerHTML =
    '<option value="">-- pick device --</option>' +
    devs
      .map(
        (d) =>
          `<option value="${esc(d.ip)}">${esc(d.hostname)} — ${esc(d.ip)} [${esc(d.site_code)} · ${esc(d.device_type || "cisco_ios")}]${
            d.ssh_supported === false ? " (non-SSH)" : ""
          }</option>`
      )
      .join("");
  if (prev && devs.some((d) => d.ip === prev)) el.value = prev;
}

function renderTopoDeviceOptions() {
  const el = $("#topo-device");
  if (!el) return;
  const sc = $("#topo-site").value;
  const devs = state.ws.devices.filter((d) => !sc || d.site_code === sc);
  const prev = el.value;
  el.innerHTML =
    '<option value="">All Devices in Site</option>' +
    devs
      .map(
        (d) =>
          `<option value="${esc(d.ip)}">${esc(d.hostname)} — ${esc(d.ip)}${
            d.ssh_supported === false ? " (non-SSH)" : ""
          }</option>`
      )
      .join("");
  if (prev && devs.some((d) => d.ip === prev)) el.value = prev;
}

function renderReportDeviceOptions() {
  const el = $("#rep-device");
  if (!el) return;
  const sc = $("#rep-site").value;
  const devs = state.ws.devices.filter((d) => !sc || d.site_code === sc);
  const prev = el.value;
  el.innerHTML =
    '<option value="">All Devices in Site</option>' +
    devs
      .map(
        (d) =>
          `<option value="${esc(d.ip)}">${esc(d.hostname)} — ${esc(d.ip)}${
            d.ssh_supported === false ? " (non-SSH)" : ""
          }</option>`
      )
      .join("");
  if (prev && devs.some((d) => d.ip === prev)) el.value = prev;
}

function renderCredentialsTable() {
  const profs = state.ws.credentials.profiles || [];
  if (!profs.length) {
    $("#cred-table-wrap").innerHTML =
      '<div class="empty-state" style="padding:14px">Belum ada profil SSH. Tambahkan di atas.</div>';
    return;
  }
  $("#cred-table-wrap").innerHTML = `
    <table>
      <thead><tr><th>Name</th><th>Username</th><th>Password</th><th>Driver</th><th>Default</th><th></th></tr></thead>
      <tbody>
        ${profs
          .map(
            (p) => `<tr>
              <td><b>${esc(p.name)}</b></td>
              <td class="mono">${esc(p.username)}</td>
              <td>${p.has_password ? '<span class="tag tag-ok">••••••</span>' : '<span class="tag tag-err">missing</span>'}</td>
              <td class="mono">${esc(p.device_type_default)}:${p.port}</td>
              <td>${p.is_default ? '<span class="tag tag-info">DEFAULT</span>' : ""}</td>
              <td>
                <button class="btn btn-ghost btn-xs" onclick="editCred('${esc(p.id)}')">Edit</button>
                <button class="btn btn-danger btn-xs" onclick="delCred('${esc(p.id)}')">Del</button>
              </td>
            </tr>`
          )
          .join("")}
      </tbody>
    </table>`;
}

window.editCred = (id) => {
  const p = (state.ws.credentials.profiles || []).find((x) => x.id === id);
  if (!p) return;
  $("#cred-id").value = p.id;
  $("#cred-name").value = p.name;
  $("#cred-user").value = p.username;
  $("#cred-pass").value = "";
  $("#cred-pass").placeholder = "Leave blank to keep existing password";
  $("#cred-secret").value = "";
  $("#cred-dtype").value = p.device_type_default;
  $("#cred-port").value = p.port;
  $("#cred-default").checked = !!p.is_default;
};

window.delCred = async (id) => {
  if (!confirm("Delete this credential profile?")) return;
  try {
    const res = await api(`/api/credentials?id=${encodeURIComponent(id)}`, { method: "DELETE" });
    renderWorkspace(res.workspace);
    toast("Credential profile deleted.");
  } catch (e) {
    toast(e.message, "err");
  }
};

function renderSitesTable() {
  const sites = state.ws.sites || [];
  if (!sites.length) {
    $("#site-table-wrap").innerHTML =
      '<div class="empty-state" style="padding:14px">Belum ada site. Tambahkan atau import batch file.</div>';
    return;
  }
  $("#site-table-wrap").innerHTML = `
    <table>
      <thead><tr><th>Code</th><th>Name</th><th>Gateway</th><th>Devices</th><th>VLANs</th><th></th></tr></thead>
      <tbody>
        ${sites
          .map((s) => {
            const dc = state.ws.devices.filter((d) => d.site_code === s.code).length;
            const vc = (state.ws.vlans[s.code] || []).length;
            return `<tr>
              <td class="mono"><b>${esc(s.code)}</b></td>
              <td>${esc(s.name)}</td>
              <td class="mono">${esc(s.gw || "-")}</td>
              <td>${dc}</td>
              <td>${vc}</td>
              <td><button class="btn btn-danger btn-xs" onclick="delSite('${esc(s.code)}')">Del</button></td>
            </tr>`;
          })
          .join("")}
      </tbody>
    </table>`;
}

window.delSite = async (code) => {
  if (!confirm(`Delete site ${code} and all its devices/VLANs?`)) return;
  try {
    const ws = await api(`/api/sites?code=${encodeURIComponent(code)}`, { method: "DELETE" });
    renderWorkspace(ws);
    toast(`Deleted site ${code}.`);
  } catch (e) {
    toast(e.message, "err");
  }
};

function renderDevicesTable() {
  const sc = $("#dev-filter-site").value;
  const q = $("#dev-search").value.trim().toLowerCase();
  const rows = state.ws.devices.filter((d) => {
    if (sc && d.site_code !== sc) return false;
    if (q && !`${d.hostname} ${d.ip} ${d.model} ${d.role} ${d.sn} ${d.device_type}`.toLowerCase().includes(q)) return false;
    return true;
  });
  if (!rows.length) {
    $("#dev-table-wrap").innerHTML =
      '<div class="empty-state" style="padding:18px">Tidak ada device cocok. Import CSV/XLSX/TXT atau tambah manual.</div>';
    return;
  }
  $("#dev-table-wrap").innerHTML = `
    <table>
      <thead><tr><th>Site</th><th>Hostname</th><th>IP</th><th>Role</th><th>Model</th><th>Driver</th><th>SSH</th><th></th></tr></thead>
      <tbody>
        ${rows
          .map(
            (d) => `<tr>
              <td class="mono">${esc(d.site_code)}</td>
              <td><b>${esc(d.hostname)}</b></td>
              <td class="mono">${esc(d.ip)}</td>
              <td>${esc(d.role)}</td>
              <td>${esc(d.model)}</td>
              <td class="mono">${esc(d.device_type || "cisco_ios")}</td>
              <td>${d.ssh_supported === false ? '<span class="tag tag-warn">No</span>' : '<span class="tag tag-ok">Yes</span>'}</td>
              <td style="white-space:nowrap">
                <button class="btn btn-ghost btn-xs" onclick="jumpToInspect('${esc(d.ip)}','${esc(d.hostname)}')">Inspect</button>
                <button class="btn btn-danger btn-xs" onclick="delDevice('${esc(d.ip)}')">Del</button>
              </td>
            </tr>`
          )
          .join("")}
      </tbody>
    </table>`;
}

window.delDevice = async (ip) => {
  if (!confirm(`Delete device ${ip}?`)) return;
  try {
    const ws = await api(`/api/devices?ip=${encodeURIComponent(ip)}`, { method: "DELETE" });
    renderWorkspace(ws);
    toast(`Deleted ${ip}.`);
  } catch (e) {
    toast(e.message, "err");
  }
};

function renderVlansTable() {
  const sc = $("#vlan-filter-site").value;
  const rows = state.ws.vlans[sc] || [];
  if (!rows.length) {
    $("#vlan-table-wrap").innerHTML =
      '<div class="empty-state" style="padding:14px">Belum ada VLAN untuk site ini.</div>';
    return;
  }
  $("#vlan-table-wrap").innerHTML = `
    <table>
      <thead><tr><th>VLAN</th><th>Name</th><th>CIDR</th><th>Gateway</th><th>Remarks</th><th></th></tr></thead>
      <tbody>
        ${rows
          .map(
            (v) => `<tr>
              <td class="mono"><b>${v.vlan_id}</b></td>
              <td>${esc(v.name)}</td>
              <td class="mono">${esc(v.cidr)}</td>
              <td class="mono">${esc(v.gateway)}</td>
              <td>${esc(v.remarks)}</td>
              <td><button class="btn btn-danger btn-xs" onclick="delVlan('${esc(sc)}',${v.vlan_id})">Del</button></td>
            </tr>`
          )
          .join("")}
      </tbody>
    </table>`;
}

window.delVlan = async (sc, vid) => {
  try {
    const ws = await api(`/api/vlans?site_code=${encodeURIComponent(sc)}&vlan_id=${vid}`, { method: "DELETE" });
    renderWorkspace(ws);
    toast(`Deleted VLAN ${vid}.`);
  } catch (e) {
    toast(e.message, "err");
  }
};

function renderChecklist(containerSel, siteCode) {
  const devs = state.ws.devices.filter(
    (d) => (!siteCode || d.site_code === siteCode) && d.ssh_supported !== false
  );
  if (!devs.length) {
    $(containerSel).innerHTML = '<div class="muted" style="padding:10px">Tidak ada device SSH di filter ini. Gunakan kolom IP ad-hoc di kanan.</div>';
    return;
  }
  $(containerSel).innerHTML = devs
    .map(
      (d) => `<label class="chk-item">
        <input type="checkbox" value="${esc(d.ip)}" />
        <span><b>${esc(d.hostname)}</b> <span class="mono muted">${esc(d.ip)}</span> <span class="tag tag-info">${esc(d.device_type || "cisco_ios")}</span></span>
      </label>`
    )
    .join("");
}

function getSelectedChecklistIps(containerSel, adhocSel) {
  const checked = $$(`${containerSel} input:checked`).map((el) => el.value);
  const adhoc = parseAdhocIps($(adhocSel).value);
  return Array.from(new Set([...checked, ...adhoc]));
}

// ---------------------------------------------------------------------------
// Tab 2: Switch & Port Check
// ---------------------------------------------------------------------------
window.jumpToInspect = (ip, hostname) => {
  switchTab("inspect");
  if (ip) {
    $("#ins-ip").value = ip;
    if (Array.from($("#ins-device").options).some((o) => o.value === ip)) {
      $("#ins-device").value = ip;
    }
    loadBaselines(ip);
    toast(`Target set to ${hostname || ip}`);
  } else if (hostname) {
    const found = state.ws.devices.find((d) => d.hostname.toLowerCase() === hostname.toLowerCase());
    if (found) {
      $("#ins-ip").value = found.ip;
      $("#ins-device").value = found.ip;
      loadBaselines(found.ip);
      toast(`Target set to ${found.hostname} (${found.ip})`);
    } else {
      toast(`Node '${hostname}' has no IP in workspace inventory.`, "warn");
    }
  }
};

function currentInspectIp() {
  return $("#ins-ip").value.trim() || $("#ins-device").value.trim();
}

async function loadBaselines(ip) {
  const sel = $("#ins-baseline");
  sel.innerHTML = '<option value="">Auto (Latest Backup)</option>';
  if (!ip) return;
  try {
    const res = await api(`/api/baselines?ip=${encodeURIComponent(ip)}`);
    for (const b of res.baselines || []) {
      const opt = document.createElement("option");
      opt.value = b.id;
      opt.textContent = b.label;
      sel.appendChild(opt);
    }
  } catch {}
}

function colorizeDiff(diffText) {
  return (diffText || "")
    .split("\n")
    .map((line) => {
      if (line.startsWith("+++") || line.startsWith("---") || line.startsWith("@@")) {
        return `<span class="diff-hdr">${esc(line)}</span>`;
      }
      if (line.startsWith("+")) return `<span class="diff-add">${esc(line)}</span>`;
      if (line.startsWith("-")) return `<span class="diff-del">${esc(line)}</span>`;
      return esc(line);
    })
    .join("\n");
}

async function runInspectSwitch() {
  const ip = currentInspectIp();
  if (!ip) return toast("Pilih device atau isi IP ad-hoc.", "warn");
  $("#inspect-output").innerHTML = `<div class="card"><div class="empty-state">Connecting read-only to ${esc(ip)}...</div></div>`;
  try {
    const data = await api("/api/inspect/switch", {
      method: "POST",
      body: JSON.stringify({ ip, ...getAuthPayload() }),
    });
    const rows = data.ports || [];
    const di = data.device_info || {};
    const pb = di.poe_budget || {};
    const poeBudgetStr = pb.available_w > 0 ? `${pb.used_w.toFixed(1)}W / ${pb.available_w.toFixed(0)}W` : `${data.summary.poe_total_watts}W`;
    $("#inspect-output").innerHTML = `
      <div class="card">
        <div class="card-head">
          <h3>${esc(data.hostname)} <span class="mono muted">${esc(data.ip)} · ${esc(data.device_type)}</span></h3>
          <span class="muted">${esc(data.clock)} · ${data.elapsed_sec}s</span>
        </div>
        <div class="summary-grid" style="margin-bottom:10px">
          <div class="kpi"><div class="lbl">Model / Type</div><div class="val" style="font-size:13.5px">${esc(di.model || "-")}</div></div>
          <div class="kpi"><div class="lbl">OS / Firmware</div><div class="val" style="font-size:13.5px">${esc(di.os || "-")}</div></div>
          <div class="kpi"><div class="lbl">Serial Number</div><div class="val mono" style="font-size:13px">${esc(di.sn || "-")}</div></div>
          <div class="kpi"><div class="lbl">Uptime</div><div class="val" style="font-size:12px">${esc(di.uptime || "-")}</div></div>
        </div>
        <div class="summary-grid">
          <div class="kpi"><div class="lbl">Total Ports</div><div class="val">${data.summary.total_ports}</div></div>
          <div class="kpi"><div class="lbl">Connected</div><div class="val" style="color:#4ade80">${data.summary.connected_ports}</div></div>
          <div class="kpi"><div class="lbl">PoE Active Ports</div><div class="val" style="color:#f59e0b">${data.summary.poe_active_ports}</div></div>
          <div class="kpi"><div class="lbl">PoE Budget Used</div><div class="val" style="font-size:15px;color:#fcd34d">⚡ ${esc(poeBudgetStr)}</div></div>
        </div>
        ${rows.length ? `<div class="table-wrap">
          <table>
            <thead><tr><th>Port</th><th>Name</th><th>Status</th><th>VLAN</th><th>Duplex/Speed</th><th>Type</th><th>PoE</th><th>Neighbor / MAC (OUI)</th><th></th></tr></thead>
            <tbody>
              ${rows
                .map(
                  (r) => `<tr>
                    <td class="mono"><b>${esc(r.port)}</b></td>
                    <td>${esc(r.name)}</td>
                    <td><span class="tag ${r.status === "connected" ? "tag-ok" : "tag-warn"}">${esc(r.status)}</span></td>
                    <td class="mono">${esc(r.vlan)}</td>
                    <td class="mono">${esc(r.duplex)}/${esc(r.speed)}</td>
                    <td>${r.device_type_tag ? `<span class="tag tag-info">${esc(r.device_type_tag)}</span>` : "-"}</td>
                    <td class="mono">${r.poe && r.poe.oper === "on" ? `<span class="tag tag-warn">⚡${esc(r.poe.watts)}W</span>` : "-"}</td>
                    <td>${esc(r.neighbor_summary)}</td>
                    <td><button class="btn btn-ghost btn-xs" onclick="quickPortCheck('${esc(data.ip)}','${esc(r.port)}')">Detail</button></td>
                  </tr>`
                )
                .join("")}
            </tbody>
          </table>
        </div>` : `<pre class="cli-out">${esc(data.raw.status || data.version_summary)}</pre>`}
      </div>
      <div class="grid-2">
        <div class="card"><div class="card-head"><h3>VLAN / Interface Output</h3></div><pre class="cli-out">${esc(data.raw.vlan)}</pre></div>
        <div class="card"><div class="card-head"><h3>Trunk / ARP / Bridge Output</h3></div><pre class="cli-out">${esc(data.raw.trunk)}</pre></div>
      </div>`;
  } catch (e) {
    $("#inspect-output").innerHTML = `<div class="card"><div class="tag tag-err">Error</div> <pre class="cli-out">${esc(e.message)}</pre></div>`;
  }
}

window.quickPortCheck = (ip, port) => {
  $("#ins-ip").value = ip;
  $("#ins-port").value = port;
  runInspectPort();
};

async function runInspectPort() {
  const ip = currentInspectIp();
  const port = $("#ins-port").value.trim();
  if (!ip || !port) return toast("Isi device/IP dan nama port (mis. Gi1/0/24).", "warn");
  $("#inspect-output").innerHTML = `<div class="card"><div class="empty-state">Checking ${esc(ip)} ${esc(port)}...</div></div>`;
  try {
    const d = await api("/api/inspect/port", {
      method: "POST",
      body: JSON.stringify({ ip, port, ...getAuthPayload() }),
    });
    const macHtml = (d.parsed.macs || [])
      .map((m) => `<tr><td class="mono">${esc(m.vlan)}</td><td class="mono"><b>${esc(m.mac)}</b></td><td>${esc(m.vendor || "Unknown OUI")}</td></tr>`)
      .join("");
    $("#inspect-output").innerHTML = `
      <div class="card">
        <div class="card-head">
          <h3>${esc(d.ip)} — ${esc(d.port_full)}</h3>
          <span class="muted">${esc(d.clock)} · ${d.elapsed_sec}s</span>
        </div>
        <div class="summary-grid">
          <div class="kpi"><div class="lbl">Status</div><div class="val" style="font-size:13px">${esc(d.parsed.line_status || "-")}</div></div>
          <div class="kpi"><div class="lbl">Speed / Media</div><div class="val" style="font-size:13px">${esc(d.parsed.speed_duplex || "-")}</div></div>
          <div class="kpi"><div class="lbl">PoE</div><div class="val" style="font-size:14px">${d.parsed.poe ? esc(d.parsed.poe.oper + " " + d.parsed.poe.watts + "W") : "N/A"}</div></div>
        </div>
        ${macHtml ? `<div class="table-wrap compact" style="margin-bottom:12px"><table><thead><tr><th>VLAN</th><th>MAC</th><th>OUI Vendor</th></tr></thead><tbody>${macHtml}</tbody></table></div>` : ""}
        <div class="grid-2">
          <div><div class="muted">Running-Config Interface</div><pre class="cli-out">${esc(d.raw.run_intf)}</pre></div>
          <div><div class="muted">Recent Logs</div><pre class="cli-out">${esc(d.raw.log || "(no matching log lines)")}</pre></div>
        </div>
        <div class="grid-2" style="margin-top:10px">
          <div><div class="muted">CDP Detail</div><pre class="cli-out">${esc(d.raw.cdp || "(none)")}</pre></div>
          <div><div class="muted">LLDP Detail</div><pre class="cli-out">${esc(d.raw.lldp || "(none)")}</pre></div>
        </div>
      </div>`;
  } catch (e) {
    $("#inspect-output").innerHTML = `<div class="card"><div class="tag tag-err">Error</div> <pre class="cli-out">${esc(e.message)}</pre></div>`;
  }
}

async function runCheckChanges() {
  const ip = currentInspectIp();
  if (!ip) return toast("Pilih device atau isi IP ad-hoc.", "warn");
  const baseline_id = $("#ins-baseline").value || null;
  $("#inspect-output").innerHTML = `<div class="card"><div class="empty-state">Diffing live config vs NVRAM &amp; baseline for ${esc(ip)}...</div></div>`;
  try {
    const d = await api("/api/check-changes", {
      method: "POST",
      body: JSON.stringify({ ip, baseline_id, ...getAuthPayload() }),
    });
    const pdRows = (d.port_status_diff.changes || [])
      .map((c) => `<tr><td class="mono"><b>${esc(c.port)}</b></td><td>${esc(c.name)}</td><td>${esc(c.summary)}</td></tr>`)
      .join("");
    $("#inspect-output").innerHTML = `
      <div class="card">
        <div class="card-head">
          <h3>Change Report — ${esc(d.hostname)} (${esc(d.ip)})</h3>
          <span class="muted">${esc(d.clock)} · ${d.elapsed_sec}s</span>
        </div>
        <div class="muted">${esc(d.last_change_run)}<br/>${esc(d.last_change_start)}</div>
        <h3 style="margin:14px 0 6px">Startup vs Running Config ${d.startup_vs_running.has_changes ? '<span class="tag tag-warn">CHANGED</span>' : '<span class="tag tag-ok">IN SYNC</span>'}</h3>
        <pre class="cli-out">${d.startup_vs_running.diff ? colorizeDiff(d.startup_vs_running.diff) : "No differences between startup-config and running-config."}</pre>
        <h3 style="margin:14px 0 6px">Baseline (${esc(d.baseline_vs_running.baseline_label)}) vs Live ${d.baseline_vs_running.has_changes ? '<span class="tag tag-warn">DIFF FOUND</span>' : '<span class="tag tag-ok">MATCH</span>'}</h3>
        <pre class="cli-out">${d.baseline_vs_running.diff ? colorizeDiff(d.baseline_vs_running.diff) : "No config differences vs selected baseline."}</pre>
        <h3 style="margin:14px 0 6px">Port Status Diff ${d.port_status_diff.source_label ? `(${esc(d.port_status_diff.source_label)})` : ""}</h3>
        ${pdRows ? `<div class="table-wrap compact"><table><thead><tr><th>Port</th><th>Name</th><th>Changes</th></tr></thead><tbody>${pdRows}</tbody></table></div>` : '<div class="muted">No port status changes detected (or no prior audit snapshot).</div>'}
      </div>`;
  } catch (e) {
    $("#inspect-output").innerHTML = `<div class="card"><div class="tag tag-err">Error</div> <pre class="cli-out">${esc(e.message)}</pre></div>`;
  }
}

// ---------------------------------------------------------------------------
// Tab 3: Topology Studio
// ---------------------------------------------------------------------------
function applyTopoTransform() {
  const { scale, tx, ty } = state.view;
  $("#topo-stage").style.transform = `translate(${tx}px, ${ty}px) scale(${scale})`;
  $("#topo-zoom-pct").textContent = `${Math.round(scale * 100)}%`;
}

function fitTopoToViewport() {
  const vp = $("#topo-viewport");
  const st = $("#topo-stage");
  const child = st.querySelector("svg, img");
  if (!child) return;
  const vw = vp.clientWidth || 800;
  const vh = vp.clientHeight || 500;
  const cw = Number(child.getAttribute("width")) || child.naturalWidth || child.getBoundingClientRect().width || 1200;
  const ch = Number(child.getAttribute("height")) || child.naturalHeight || child.getBoundingClientRect().height || 800;
  const fit = Math.min(vw / cw, vh / ch, 1.0) * 0.94;
  state.view.scale = Math.max(0.15, fit);
  state.view.tx = (vw - cw * state.view.scale) / 2;
  state.view.ty = (vh - ch * state.view.scale) / 2;
  applyTopoTransform();
}

function attachSvgNodeClicks() {
  $$("#topo-stage .topo-node").forEach((g) => {
    g.addEventListener("click", (ev) => {
      if (state.view.moved) return;
      ev.stopPropagation();
      jumpToInspect(g.getAttribute("data-ip") || "", g.getAttribute("data-hostname") || "");
    });
  });
}

function displayTopoSvg(svgText, title, id = "") {
  state.activeTopo = { id, title, svg: svgText, url: "", format: "svg" };
  $("#topo-current-title").textContent = title;
  $("#topo-stage").innerHTML = svgText;
  $("#btn-topo-dl-svg").disabled = false;
  $("#btn-topo-dl-png").disabled = false;
  if ($("#btn-topo-dl-pdf")) $("#btn-topo-dl-pdf").disabled = false;
  attachSvgNodeClicks();
  setTimeout(fitTopoToViewport, 30);
}

async function displayTopoAsset(rec) {
  state.activeTopo = { id: rec.id, title: rec.title, svg: "", url: rec.url, format: rec.format };
  $("#topo-current-title").textContent = rec.title;
  if (rec.format === "svg") {
    const res = await fetch(rec.url);
    const svgText = await res.text();
    state.activeTopo.svg = svgText;
    $("#topo-stage").innerHTML = svgText;
    $("#btn-topo-dl-svg").disabled = false;
    $("#btn-topo-dl-png").disabled = false;
    if ($("#btn-topo-dl-pdf")) $("#btn-topo-dl-pdf").disabled = false;
    attachSvgNodeClicks();
    setTimeout(fitTopoToViewport, 30);
  } else {
    $("#topo-stage").innerHTML = `<img src="${esc(rec.url)}" alt="${esc(rec.title)}" draggable="false" />`;
    const img = $("#topo-stage img");
    img.onload = fitTopoToViewport;
    $("#btn-topo-dl-svg").disabled = true;
    $("#btn-topo-dl-png").disabled = false;
    if ($("#btn-topo-dl-pdf")) $("#btn-topo-dl-pdf").disabled = false;
  }
  $$(".gallery-item").forEach((el) => el.classList.toggle("active", el.dataset.id === rec.id));
}

async function loadTopologies() {
  try {
    const res = await api("/api/topologies");
    state.topologies = res.topologies || [];
    $("#topo-count").textContent = `${state.topologies.length} items`;
    $("#qs-topos").textContent = state.topologies.length;
    if (!state.topologies.length) {
      $("#topo-gallery-list").innerHTML = '<div class="empty-state" style="padding:18px">Belum ada topologi tersimpan.</div>';
      return;
    }
    $("#topo-gallery-list").innerHTML = state.topologies
      .map(
        (t) => `<div class="gallery-item ${state.activeTopo.id === t.id ? "active" : ""}" data-id="${esc(t.id)}">
          <div class="gi-title">${esc(t.title)}</div>
          <div class="gi-meta">
            <span>${esc(t.site_code || "GENERAL")} · ${esc(t.format.toUpperCase())}</span>
            <span>${esc(t.source)}</span>
          </div>
          <div class="gi-actions">
            <a class="btn btn-ghost btn-xs" href="${esc(t.url)}&download=1" onclick="event.stopPropagation()">Download</a>
            <button class="btn btn-danger btn-xs" onclick="event.stopPropagation(); delTopo('${esc(t.id)}')">Del</button>
          </div>
        </div>`
      )
      .join("");
    $$(".gallery-item").forEach((el) => {
      el.addEventListener("click", () => {
        const rec = state.topologies.find((x) => x.id === el.dataset.id);
        if (rec) displayTopoAsset(rec);
      });
    });
  } catch (e) {
    toast(e.message, "err");
  }
}

window.delTopo = async (id) => {
  if (!confirm("Delete this topology from gallery?")) return;
  try {
    await api(`/api/topologies?id=${encodeURIComponent(id)}`, { method: "DELETE" });
    await loadTopologies();
    toast("Topology deleted.");
  } catch (e) {
    toast(e.message, "err");
  }
};

async function loadIconLibrary() {
  try {
    const cat = await api("/api/topologies/icons");
    state.iconsCatalog = cat;
    $("#topo-icon-strip").innerHTML = (cat.icons || [])
      .map(
        (ic) => `<div class="icon-tile">
          <svg viewBox="0 0 ${Math.max(ic.w, 96)} ${Math.max(ic.h, 54)}" width="84" height="50">
            ${cat.defs}
            <use href="#${esc(ic.id)}" x="${(Math.max(ic.w, 96) - ic.w) / 2}" y="${(Math.max(ic.h, 54) - ic.h) / 2}"/>
          </svg>
          <div class="it-label">${esc(ic.label)}</div>
        </div>`
      )
      .join("");
  } catch {}
}

async function generateTopology() {
  const mode = $("#topo-mode").value;
  const site_code = $("#topo-site").value;
  const deviceIp = $("#topo-device") ? $("#topo-device").value : "";
  const title = $("#topo-title").value.trim();
  const theme = $("#topo-theme").value;
  const layout = $("#topo-layout") ? $("#topo-layout").value : "blueprint";
  const include_aps = $("#topo-include-aps").checked;
  const include_endpoints = $("#topo-include-endpoints") ? $("#topo-include-endpoints").checked : true;
  const save = $("#topo-save-gallery").checked;
  $("#topo-stage").innerHTML = '<div class="empty-state" style="padding:120px 60px">Discovering devices, APs, CCTV, PCs, PoE &amp; generating isometric topology...</div>';
  try {
    const res = await api("/api/topologies/generate", {
      method: "POST",
      body: JSON.stringify({
        mode,
        site_code,
        ...(deviceIp ? { ips: [deviceIp] } : {}),
        title,
        theme,
        layout,
        include_aps,
        include_endpoints,
        save,
        ...getAuthPayload(),
      }),
    });
    displayTopoSvg(res.svg, res.title, res.saved ? res.saved.id : "");
    toast(`Generated ${res.node_count} nodes, ${res.link_count} links.`);
    if (res.warnings && res.warnings.length) {
      toast(`${res.warnings.length} device(s) skipped during live discovery.`, "warn");
    }
    if (save) await loadTopologies();
  } catch (e) {
    toast(e.message, "err");
    $("#topo-stage").innerHTML = `<div class="empty-state">${esc(e.message)}</div>`;
  }
}

function downloadBlob(blob, filename) {
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = filename;
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 1500);
}

function exportCurrentSvg() {
  if (!state.activeTopo.svg) return;
  const slug = (state.activeTopo.title || "topology").replace(/[^A-Za-z0-9_-]+/g, "_");
  downloadBlob(new Blob([state.activeTopo.svg], { type: "image/svg+xml;charset=utf-8" }), `${slug}.svg`);
}

function exportCurrentPng() {
  const slug = (state.activeTopo.title || "topology").replace(/[^A-Za-z0-9_-]+/g, "_");
  if (state.activeTopo.format !== "svg" && state.activeTopo.url) {
    const a = document.createElement("a");
    a.href = state.activeTopo.url + "&download=1";
    a.download = `${slug}.${state.activeTopo.format}`;
    a.click();
    return;
  }
  const svgEl = $("#topo-stage svg");
  if (!svgEl) return;
  const w = Number(svgEl.getAttribute("width")) || 1800;
  const h = Number(svgEl.getAttribute("height")) || 1000;
  const scale = 1.5;
  const svgBlob = new Blob([state.activeTopo.svg], { type: "image/svg+xml;charset=utf-8" });
  const url = URL.createObjectURL(svgBlob);
  const img = new Image();
  img.onload = () => {
    const canvas = document.createElement("canvas");
    canvas.width = Math.round(w * scale);
    canvas.height = Math.round(h * scale);
    const ctx = canvas.getContext("2d");
    ctx.drawImage(img, 0, 0, canvas.width, canvas.height);
    URL.revokeObjectURL(url);
    canvas.toBlob((blob) => {
      if (blob) downloadBlob(blob, `${slug}.png`);
    }, "image/png");
  };
  img.onerror = () => {
    URL.revokeObjectURL(url);
    toast("Failed to rasterize SVG to PNG.", "err");
  };
  img.src = url;
}

async function exportCurrentPdf() {
  if (!state.activeTopo.svg && !state.activeTopo.id) return toast("Load atau generate topologi dulu.", "warn");
  const slug = (state.activeTopo.title || "topology").replace(/[^A-Za-z0-9_-]+/g, "_");
  const btn = $("#btn-topo-dl-pdf");
  if (btn) btn.disabled = true;
  toast("Generating Landscape A3 Topology PDF...");
  try {
    const resp = await fetch("/api/topologies/export-pdf", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        svg: state.activeTopo.svg || "",
        id: state.activeTopo.id || "",
        title: state.activeTopo.title || "Network Topology Diagram",
      }),
    });
    if (!resp.ok) {
      const err = await resp.json().catch(() => ({ error: `HTTP ${resp.status}` }));
      throw new Error(err.error || `HTTP ${resp.status}`);
    }
    const blob = await resp.blob();
    downloadBlob(blob, `${slug}.pdf`);
    toast(`Exported ${slug}.pdf`);
  } catch (e) {
    toast(e.message, "err");
  } finally {
    if (btn) btn.disabled = false;
  }
}

async function exportAllSitesTopoPdf() {
  const mode = $("#topo-mode").value;
  const theme = $("#topo-theme").value;
  const layout = $("#topo-layout") ? $("#topo-layout").value : "blueprint";
  const include_aps = $("#topo-include-aps").checked;
  const include_endpoints = $("#topo-include-endpoints") ? $("#topo-include-endpoints").checked : true;
  const btn = $("#btn-topo-all-pdf");
  if (btn) btn.disabled = true;
  toast("Generating multi-page All-Sites Topology PDF (Landscape A3)...");
  try {
    const resp = await fetch("/api/topologies/export-pdf", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        all_sites: true,
        mode,
        theme,
        layout,
        include_aps,
        include_endpoints,
        ...getAuthPayload(),
      }),
    });
    if (!resp.ok) {
      const err = await resp.json().catch(() => ({ error: `HTTP ${resp.status}` }));
      throw new Error(err.error || `HTTP ${resp.status}`);
    }
    const blob = await resp.blob();
    downloadBlob(blob, "Network_Topology_All_Sites.pdf");
    toast("Exported Network_Topology_All_Sites.pdf");
  } catch (e) {
    toast(e.message, "err");
  } finally {
    if (btn) btn.disabled = false;
  }
}

// ---------------------------------------------------------------------------
// Tab 4: Reports (Excel & PDF — White-Label)
// ---------------------------------------------------------------------------
async function loadReports() {
  const wrap = $("#rep-history");
  if (!wrap) return;
  try {
    const res = await api("/api/reports");
    const items = res.reports || [];
    if (!items.length) {
      wrap.innerHTML = '<div class="empty-state" style="padding:14px">Belum ada report. Pilih site atau device lalu klik Generate Report.</div>';
      return;
    }
    wrap.innerHTML = `
      <table>
        <thead><tr><th>Scope</th><th>Type / Mode</th><th>Created</th><th>Stats</th><th>Export</th><th></th></tr></thead>
        <tbody>
          ${items
            .map((r) => {
              const isTopoOnly = r.report_type === "topology";
              const stats = isTopoOnly
                ? `${r.page_count || 1} page(s) · ${r.endpoint_count || 0} nodes · ${r.port_count || 0} links`
                : `${r.device_count}d · ${r.port_count}p · ${r.vlan_count}v · ${r.endpoint_count}ep`;
              return `<tr>
                <td><b>${esc(r.scope_label)}</b><div class="muted">${esc(r.organization)}</div></td>
                <td><span class="tag ${isTopoOnly ? "tag-warn" : "tag-info"}">${isTopoOnly ? "topology-pdf" : "full"}</span> <span class="tag tag-info">${esc(r.mode)}</span></td>
                <td class="mono">${esc((r.created_at || "").replace("T", " "))}</td>
                <td class="muted">${esc(stats)}</td>
                <td style="white-space:nowrap">
                  ${r.has_xlsx ? `<a class="btn btn-primary btn-xs" href="${esc(r.xlsx_url)}">Excel</a>` : ""}
                  ${r.has_pdf && !isTopoOnly ? `<a class="btn btn-accent btn-xs" href="${esc(r.pdf_url)}">Full PDF</a>` : ""}
                  ${r.has_topo_pdf ? `<a class="btn btn-primary btn-xs" href="${esc(r.topo_pdf_url)}">Topology PDF</a>` : (r.has_pdf && isTopoOnly ? `<a class="btn btn-primary btn-xs" href="${esc(r.pdf_url)}">Topology PDF</a>` : "")}
                  ${r.has_html ? `<a class="btn btn-ghost btn-xs" href="${esc(r.html_url)}&amp;preview=1" target="_blank" rel="noopener">Preview</a>` : ""}
                </td>
                <td><button class="btn btn-danger btn-xs" onclick="delReport('${esc(r.id)}')">Del</button></td>
              </tr>`;
            })
            .join("")}
        </tbody>
      </table>`;
  } catch (e) {
    toast(e.message, "err");
  }
}

window.delReport = async (id) => {
  if (!confirm("Delete this report bundle?")) return;
  try {
    await api(`/api/reports?id=${encodeURIComponent(id)}`, { method: "DELETE" });
    await loadReports();
    toast("Report deleted.");
  } catch (e) {
    toast(e.message, "err");
  }
};

async function runGenerateReport() {
  const site_code = $("#rep-site").value;
  const deviceIp = $("#rep-device").value;
  const mode = $("#rep-mode").value;
  const organization = $("#rep-org").value.trim();
  const project_title = $("#rep-title").value.trim();
  const author = $("#rep-author").value.trim();
  const doc_version = $("#rep-version").value.trim() || "1.0";
  const include_aps = $("#rep-include-aps").checked;
  const include_endpoints = $("#rep-include-endpoints").checked;
  const btn = $("#btn-rep-generate");
  btn.disabled = true;
  $("#rep-result").innerHTML = `<div class="card"><div class="empty-state">Generating Excel (.xlsx), Full PDF (.pdf) &amp; Landscape A3 Topology PDF with 3D isometric diagram...</div></div>`;
  try {
    const r = await api("/api/reports/generate", {
      method: "POST",
      body: JSON.stringify({
        site_code,
        ...(deviceIp ? { ips: [deviceIp] } : {}),
        mode,
        organization,
        project_title,
        author,
        doc_version,
        include_aps,
        include_endpoints,
        ...getAuthPayload(),
      }),
    });
    $("#rep-result").innerHTML = `<div class="card">
      <div class="card-head">
        <h3>Report Ready — ${esc(r.scope_label)}</h3>
        <div class="btn-row-tight">
          ${r.has_xlsx ? `<a class="btn btn-primary btn-sm" href="${esc(r.xlsx_url)}">Excel (.xlsx)</a>` : ""}
          ${r.has_pdf ? `<a class="btn btn-accent btn-sm" href="${esc(r.pdf_url)}">Full PDF (.pdf)</a>` : ""}
          ${r.has_topo_pdf ? `<a class="btn btn-primary btn-sm" href="${esc(r.topo_pdf_url)}">Topology PDF (A3)</a>` : ""}
          ${r.has_html ? `<a class="btn btn-ghost btn-sm" href="${esc(r.html_url)}&amp;preview=1" target="_blank" rel="noopener">Preview HTML ↗</a>` : ""}
        </div>
      </div>
      <div class="summary-grid">
        <div class="kpi"><div class="lbl">Devices</div><div class="val">${r.device_count}</div></div>
        <div class="kpi"><div class="lbl">Ports</div><div class="val">${r.port_count}</div></div>
        <div class="kpi"><div class="lbl">VLANs</div><div class="val">${r.vlan_count}</div></div>
        <div class="kpi"><div class="lbl">Endpoints &amp; APs</div><div class="val">${r.endpoint_count}</div></div>
        <div class="kpi"><div class="lbl">Findings</div><div class="val">${r.finding_count}</div></div>
      </div>
      ${r.warnings && r.warnings.length ? `<div class="muted">Notes: ${r.warnings.map(esc).join(" | ")}</div>` : ""}
    </div>`;
    toast(`Report generated (${r.scope_label}).`);
    await loadReports();
  } catch (err) {
    toast(err.message, "err");
    $("#rep-result").innerHTML = `<div class="card"><span class="tag tag-err">Error</span> <pre class="cli-out">${esc(err.message)}</pre></div>`;
  } finally {
    btn.disabled = false;
  }
}

async function runGenerateTopologyPdf() {
  const site_code = $("#rep-site").value;
  const deviceIp = $("#rep-device").value;
  const mode = $("#rep-mode").value;
  const organization = $("#rep-org").value.trim();
  const project_title = $("#rep-title").value.trim() || "Network Topology Diagram";
  const author = $("#rep-author").value.trim();
  const doc_version = $("#rep-version").value.trim() || "1.0";
  const include_aps = $("#rep-include-aps").checked;
  const include_endpoints = $("#rep-include-endpoints").checked;
  const btn = $("#btn-rep-topo-pdf");
  if (btn) btn.disabled = true;
  $("#rep-result").innerHTML = `<div class="card"><div class="empty-state">Generating dedicated Landscape A3 3D Isometric Topology PDF (${!site_code && !deviceIp ? "multi-page All Sites" : "single sheet"})...</div></div>`;
  try {
    const r = await api("/api/reports/topology-pdf", {
      method: "POST",
      body: JSON.stringify({
        site_code,
        ...(deviceIp ? { ips: [deviceIp] } : {}),
        mode,
        organization,
        project_title,
        author,
        doc_version,
        include_aps,
        include_endpoints,
        theme: "light",
        ...getAuthPayload(),
      }),
    });
    $("#rep-result").innerHTML = `<div class="card">
      <div class="card-head">
        <h3>Topology PDF Ready — ${esc(r.scope_label)}</h3>
        <div class="btn-row-tight">
          <a class="btn btn-primary btn-sm" href="${esc(r.topo_pdf_url || r.pdf_url)}">Download Topology PDF (A3)</a>
        </div>
      </div>
      <div class="summary-grid">
        <div class="kpi"><div class="lbl">Pages</div><div class="val">${r.page_count || 1}</div></div>
        <div class="kpi"><div class="lbl">Devices</div><div class="val">${r.device_count}</div></div>
        <div class="kpi"><div class="lbl">Total Nodes</div><div class="val">${r.endpoint_count}</div></div>
        <div class="kpi"><div class="lbl">Total Links</div><div class="val">${r.port_count}</div></div>
      </div>
      ${r.warnings && r.warnings.length ? `<div class="muted">Notes: ${r.warnings.map(esc).join(" | ")}</div>` : ""}
    </div>`;
    toast(`Topology PDF generated (${r.scope_label}).`);
    await loadReports();
  } catch (err) {
    toast(err.message, "err");
    $("#rep-result").innerHTML = `<div class="card"><span class="tag tag-err">Error</span> <pre class="cli-out">${esc(err.message)}</pre></div>`;
  } finally {
    if (btn) btn.disabled = false;
  }
}

// ---------------------------------------------------------------------------
// Tab 5: Backups
// ---------------------------------------------------------------------------
async function loadBackupBatches() {
  try {
    const res = await api("/api/backups");
    const batches = res.batches || [];
    if (!batches.length) {
      $("#bk-batches").innerHTML = '<div class="muted">Belum ada batch backup tersimpan.</div>';
      return;
    }
    $("#bk-batches").innerHTML = batches
      .map(
        (b) => `<div class="batch-card">
          <div class="batch-head">
            <div><b>${esc(b.batch_id)}</b> <span class="muted">(${b.file_count} files)</span></div>
            <a class="btn btn-accent btn-xs" href="${esc(b.zip_url)}">Download ZIP</a>
          </div>
          <div class="batch-files">
            ${b.files
              .map(
                (f) => `<button class="chip" onclick="viewBackupFile('${esc(f.relpath)}','${esc(f.name)}')">${esc(f.site)}/${esc(f.name)}</button>`
              )
              .join("")}
          </div>
        </div>`
      )
      .join("");
  } catch (e) {
    toast(e.message, "err");
  }
}

window.viewBackupFile = async (relpath, name) => {
  try {
    const res = await fetch(`/api/backups/file?path=${encodeURIComponent(relpath)}`);
    const txt = await res.text();
    openModal(name, txt);
  } catch (e) {
    toast(e.message, "err");
  }
};

// ---------------------------------------------------------------------------
// Init & Events
// ---------------------------------------------------------------------------
async function refreshWorkspace() {
  try {
    const ws = await api("/api/workspace");
    renderWorkspace(ws);
  } catch (e) {
    toast(`Failed loading workspace: ${e.message}`, "err");
  }
}

function bindEvents() {
  $$(".tab").forEach((t) => t.addEventListener("click", () => switchTab(t.dataset.tab)));
  $$("[data-goto]").forEach((btn) => btn.addEventListener("click", () => switchTab(btn.dataset.goto)));
  $("#btn-refresh-ws").addEventListener("click", async () => {
    await refreshWorkspace();
    await loadTopologies();
    toast("Workspace refreshed.");
  });

  // Inspect
  $("#ins-site").addEventListener("change", renderInspectDeviceOptions);
  $("#ins-device").addEventListener("change", () => {
    const ip = $("#ins-device").value;
    if (ip) {
      $("#ins-ip").value = "";
      loadBaselines(ip);
    }
  });
  $("#btn-ins-switch").addEventListener("click", runInspectSwitch);
  $("#btn-ins-port").addEventListener("click", runInspectPort);
  $("#btn-check-changes").addEventListener("click", runCheckChanges);

  // Topology Studio
  $("#topo-site").addEventListener("change", renderTopoDeviceOptions);
  $("#btn-topo-generate").addEventListener("click", generateTopology);

  // Reports (Excel & PDF)
  if ($("#rep-site")) $("#rep-site").addEventListener("change", renderReportDeviceOptions);
  if ($("#btn-rep-generate")) $("#btn-rep-generate").addEventListener("click", runGenerateReport);
  if ($("#btn-rep-topo-pdf")) $("#btn-rep-topo-pdf").addEventListener("click", runGenerateTopologyPdf);
  if ($("#btn-rep-refresh")) $("#btn-rep-refresh").addEventListener("click", loadReports);
  $("#btn-topo-dl-svg").addEventListener("click", exportCurrentSvg);
  $("#btn-topo-dl-png").addEventListener("click", exportCurrentPng);
  if ($("#btn-topo-dl-pdf")) $("#btn-topo-dl-pdf").addEventListener("click", exportCurrentPdf);
  if ($("#btn-topo-all-pdf")) $("#btn-topo-all-pdf").addEventListener("click", exportAllSitesTopoPdf);
  $("#btn-zoom-in").addEventListener("click", () => { state.view.scale = Math.min(4, state.view.scale * 1.2); applyTopoTransform(); });
  $("#btn-zoom-out").addEventListener("click", () => { state.view.scale = Math.max(0.12, state.view.scale / 1.2); applyTopoTransform(); });
  $("#btn-zoom-reset").addEventListener("click", fitTopoToViewport);

  const vp = $("#topo-viewport");
  vp.addEventListener("wheel", (e) => {
    e.preventDefault();
    const rect = vp.getBoundingClientRect();
    const mx = e.clientX - rect.left;
    const my = e.clientY - rect.top;
    const factor = e.deltaY < 0 ? 1.12 : 1 / 1.12;
    const next = Math.max(0.12, Math.min(5, state.view.scale * factor));
    state.view.tx = mx - ((mx - state.view.tx) * next) / state.view.scale;
    state.view.ty = my - ((my - state.view.ty) * next) / state.view.scale;
    state.view.scale = next;
    applyTopoTransform();
  }, { passive: false });
  vp.addEventListener("mousedown", (e) => {
    state.view.dragging = true;
    state.view.moved = false;
    state.view.sx = e.clientX - state.view.tx;
    state.view.sy = e.clientY - state.view.ty;
    vp.classList.add("dragging");
  });
  window.addEventListener("mousemove", (e) => {
    if (!state.view.dragging) return;
    const ntx = e.clientX - state.view.sx;
    const nty = e.clientY - state.view.sy;
    if (Math.abs(ntx - state.view.tx) > 3 || Math.abs(nty - state.view.ty) > 3) state.view.moved = true;
    state.view.tx = ntx;
    state.view.ty = nty;
    applyTopoTransform();
  });
  window.addEventListener("mouseup", () => {
    state.view.dragging = false;
    vp.classList.remove("dragging");
    setTimeout(() => { state.view.moved = false; }, 0);
  });

  $("#topo-upload-input").addEventListener("change", async (e) => {
    const file = e.target.files[0];
    if (!file) return;
    try {
      const b64 = await readFileAsBase64(file);
      const res = await api("/api/topologies/upload", {
        method: "POST",
        body: JSON.stringify({
          filename: file.name,
          content_b64: b64,
          site_code: $("#topo-site").value,
        }),
      });
      await loadTopologies();
      displayTopoAsset(res.topology);
      toast(`Uploaded ${file.name}`);
    } catch (err) {
      toast(err.message, "err");
    }
    e.target.value = "";
  });

  // Credential CRUD
  $("#form-cred").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      const res = await api("/api/credentials", {
        method: "POST",
        body: JSON.stringify({
          id: $("#cred-id").value,
          name: $("#cred-name").value.trim(),
          username: $("#cred-user").value.trim(),
          password: $("#cred-pass").value,
          secret: $("#cred-secret").value,
          device_type_default: $("#cred-dtype").value,
          port: Number($("#cred-port").value || 22),
          is_default: $("#cred-default").checked,
        }),
      });
      renderWorkspace(res.workspace);
      $("#form-cred").reset();
      $("#cred-id").value = "";
      $("#cred-port").value = "22";
      toast("Credential profile saved.");
    } catch (err) {
      toast(err.message, "err");
    }
  });
  $("#btn-cred-clear").addEventListener("click", () => {
    $("#form-cred").reset();
    $("#cred-id").value = "";
    $("#cred-port").value = "22";
    $("#cred-pass").placeholder = "SSH Password";
  });

  // Sites CRUD
  $("#form-site").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      const ws = await api("/api/sites", {
        method: "POST",
        body: JSON.stringify({
          code: $("#site-code").value.trim(),
          name: $("#site-name").value.trim(),
          gw: $("#site-gw").value.trim(),
          cred_id: $("#site-cred").value,
        }),
      });
      renderWorkspace(ws);
      $("#form-site").reset();
      toast("Site saved.");
    } catch (err) {
      toast(err.message, "err");
    }
  });

  // Batch Import File & Paste
  const doImport = async (payload) => {
    try {
      const res = await api("/api/devices/import", {
        method: "POST",
        body: JSON.stringify({
          default_site: $("#imp-default-site").value || "DEFAULT",
          default_device_type: $("#imp-default-dtype").value,
          default_cred_id: $("#imp-default-cred").value,
          mode: $("#imp-mode").value,
          ...payload,
        }),
      });
      renderWorkspace(res.workspace);
      const msg = `Imported: +${res.added} added, ${res.updated} updated, ${res.skipped} skipped, ${res.vlans_imported} VLANs, ${res.links_imported} links, ${res.creds_created} new cred profiles.`;
      $("#imp-result").textContent = msg;
      toast(msg);
    } catch (err) {
      toast(err.message, "err");
      $("#imp-result").textContent = err.message;
    }
  };
  $("#imp-file-input").addEventListener("change", async (e) => {
    const f = e.target.files[0];
    if (!f) return;
    const b64 = await readFileAsBase64(f);
    await doImport({ filename: f.name, content_b64: b64 });
    e.target.value = "";
  });
  $("#btn-imp-paste").addEventListener("click", async () => {
    const text = $("#imp-paste-text").value.trim();
    if (!text) return toast("Paste at least one device line.", "warn");
    await doImport({ text });
    $("#imp-paste-text").value = "";
  });

  // Single Device CRUD + Filter
  $("#form-device").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      const ws = await api("/api/devices", {
        method: "POST",
        body: JSON.stringify({
          ip: $("#dev-ip").value.trim(),
          hostname: $("#dev-hostname").value.trim(),
          site_code: $("#dev-site").value,
          role: $("#dev-role").value.trim(),
          model: $("#dev-model").value.trim(),
          device_type: $("#dev-dtype").value,
          cred_id: $("#dev-cred").value,
        }),
      });
      renderWorkspace(ws);
      $("#form-device").reset();
      $("#dev-role").value = "Access / Dist (L2)";
      toast("Device saved.");
    } catch (err) {
      toast(err.message, "err");
    }
  });
  $("#dev-filter-site").addEventListener("change", renderDevicesTable);
  $("#dev-search").addEventListener("input", renderDevicesTable);

  // VLANs
  $("#vlan-filter-site").addEventListener("change", renderVlansTable);
  $("#form-vlan").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      const ws = await api("/api/vlans", {
        method: "POST",
        body: JSON.stringify({
          site_code: $("#vlan-filter-site").value,
          vlan_id: Number($("#vlan-id").value),
          name: $("#vlan-name").value.trim(),
          cidr: $("#vlan-cidr").value.trim(),
          gateway: $("#vlan-gw").value.trim(),
          remarks: $("#vlan-remarks").value.trim(),
        }),
      });
      renderWorkspace(ws);
      $("#form-vlan").reset();
      toast("VLAN saved.");
    } catch (err) {
      toast(err.message, "err");
    }
  });
  $("#vlan-file-input").addEventListener("change", async (e) => {
    const f = e.target.files[0];
    if (!f) return;
    try {
      const b64 = await readFileAsBase64(f);
      const res = await api("/api/vlans/import", {
        method: "POST",
        body: JSON.stringify({ filename: f.name, content_b64: b64, default_site: $("#vlan-filter-site").value }),
      });
      renderWorkspace(res.workspace);
      toast(`Imported ${res.imported} VLAN(s).`);
    } catch (err) {
      toast(err.message, "err");
    }
    e.target.value = "";
  });

  // Backups
  $("#bk-site-filter").addEventListener("change", () => renderChecklist("#bk-checklist", $("#bk-site-filter").value));
  $("#btn-bk-all").addEventListener("click", () => $$("#bk-checklist input").forEach((c) => (c.checked = true)));
  $("#btn-bk-none").addEventListener("click", () => $$("#bk-checklist input").forEach((c) => (c.checked = false)));
  $("#btn-bk-refresh").addEventListener("click", loadBackupBatches);
  $("#btn-bk-run").addEventListener("click", async () => {
    const ips = getSelectedChecklistIps("#bk-checklist", "#bk-adhoc");
    if (!ips.length) return toast("Select at least 1 device or enter an IP.", "warn");
    $("#bk-result").innerHTML = `<div class="card"><div class="empty-state">Backing up ${ips.length} device(s) in parallel...</div></div>`;
    try {
      const res = await api("/api/backup", {
        method: "POST",
        body: JSON.stringify({ ips, include_audit: $("#bk-audit").checked, ...getAuthPayload() }),
      });
      $("#bk-result").innerHTML = `<div class="card">
        <div class="card-head">
          <h3>Batch ${esc(res.batch_id)} — ${res.success}/${res.total} OK</h3>
          <a class="btn btn-accent btn-sm" href="${esc(res.zip_url)}">Download ZIP (${res.files_in_zip} files)</a>
        </div>
        <div class="table-wrap compact"><table><thead><tr><th>Hostname</th><th>IP</th><th>Status</th><th>Size / Error</th></tr></thead><tbody>
          ${res.results.map((r) => `<tr><td>${esc(r.hostname)}</td><td class="mono">${esc(r.ip)}</td><td>${r.ok ? '<span class="tag tag-ok">OK</span>' : '<span class="tag tag-err">FAIL</span>'}</td><td>${r.ok ? esc(r.size + " B") : esc(r.error)}</td></tr>`).join("")}
        </tbody></table></div>
      </div>`;
      await loadBackupBatches();
    } catch (err) {
      toast(err.message, "err");
    }
  });

  // CLI Runner
  $("#cli-site-filter").addEventListener("change", () => renderChecklist("#cli-checklist", $("#cli-site-filter").value));
  $("#btn-cli-all").addEventListener("click", () => $$("#cli-checklist input").forEach((c) => (c.checked = true)));
  $("#btn-cli-none").addEventListener("click", () => $$("#cli-checklist input").forEach((c) => (c.checked = false)));
  $$(".chip[data-cmd]").forEach((ch) => ch.addEventListener("click", () => ($("#cli-cmd").value = ch.dataset.cmd)));
  $("#btn-cli-run").addEventListener("click", async () => {
    const ips = getSelectedChecklistIps("#cli-checklist", "#cli-adhoc");
    const command = $("#cli-cmd").value.trim();
    if (!ips.length || !command) return toast("Select devices and enter a read-only command.", "warn");
    $("#cli-result").innerHTML = `<div class="card"><div class="empty-state">Running '${esc(command)}' on ${ips.length} device(s)...</div></div>`;
    try {
      const res = await api("/api/cli", {
        method: "POST",
        body: JSON.stringify({ ips, command, ...getAuthPayload() }),
      });
      $("#cli-result").innerHTML = res.results
        .map(
          (r) => `<div class="card">
            <div class="card-head">
              <h3>${esc(r.hostname)} <span class="mono muted">${esc(r.ip)}</span></h3>
              <span>${r.ok ? '<span class="tag tag-ok">OK</span>' : '<span class="tag tag-err">FAIL</span>'} <span class="muted">${r.elapsed_sec}s</span></span>
            </div>
            <pre class="cli-out">${esc(r.ok ? r.output : r.error)}</pre>
          </div>`
        )
        .join("");
    } catch (err) {
      toast(err.message, "err");
      $("#cli-result").innerHTML = `<div class="card"><span class="tag tag-err">BLOCKED</span> <pre class="cli-out">${esc(err.message)}</pre></div>`;
    }
  });

  // Modal
  $("#modal-close").addEventListener("click", closeModal);
  $("#modal-close-bg").addEventListener("click", closeModal);
}

function showUpdateModal(info) {
  const localLbl = info.local_sha ? `v${info.local_version || "?"} (${info.local_sha})` : `v${info.local_version || "?"}`;
  const remoteLbl = info.remote_sha ? `v${info.remote_version || "?"} (${info.remote_sha})` : `v${info.remote_version || "?"}`;
  const lines = [
    `Update baru NetOps Studio tersedia di GitHub!`,
    ``,
    `Versi lokal kamu : ${localLbl}`,
    `Versi terbaru    : ${remoteLbl}${info.remote_date ? " — " + info.remote_date : ""}`,
    `Ringkasan update : ${info.remote_message || "-"}`,
    ``,
    `Aman: folder data/ & logs/ (device, credential, backup, report) TIDAK tersentuh saat update.`,
    ``,
  ];
  if (info.can_self_update) {
    lines.push(
      `--- Opsi 1: Otomatis dari Web App ---`,
      `Klik tombol "Update Sekarang (1-Klik)" di banner kuning atas, lalu restart aplikasi.`,
      ``,
      `--- Opsi 2: Script 1-Klik / Manual ---`,
      `Windows     : double-click update.bat  (atau .\\update.ps1)`,
      `Linux/macOS : ./update.sh`,
      `Manual      : git pull --ff-only origin main && pip install -r requirements.txt`
    );
  } else {
    lines.push(
      `--- Cara Update (Download ZIP GitHub) ---`,
      `1. Download ZIP terbaru dari GitHub`,
      `2. Extract & timpa file kode (JANGAN hapus folder data/)`,
      `3. Jalankan: pip install -r requirements.txt`,
      `4. Restart aplikasi (start.bat / ./start.sh)`
    );
  }
  lines.push(``, `Repo GitHub: ${info.repo_url || "https://github.com/hendrapxl/netops-studio"}`);
  openModal("Update NetOps Studio Tersedia", lines.join("\n"));
}

async function applySelfUpdate() {
  if (!confirm("Tarik update terbaru dari GitHub sekarang? Folder data/ kamu tetap aman.")) return;
  const btn = $("#btn-apply-update-now");
  if (btn) {
    btn.disabled = true;
    btn.textContent = "Updating...";
  }
  toast("Menarik update terbaru dari GitHub...");
  try {
    const res = await api("/api/update-apply", { method: "POST", body: "{}" });
    const out = [res.message || ""];
    if (res.git_output) out.push("", "--- git pull ---", res.git_output);
    if (res.pip_output) out.push("", "--- pip install ---", res.pip_output);
    openModal(res.ok ? "Update Selesai" : "Update Gagal", out.join("\n"));
    if (res.ok) {
      toast("Update selesai! Restart aplikasi untuk memuat versi baru.");
      const banner = $("#global-update-banner");
      if (banner) banner.style.display = "none";
      const nb = $("#btn-update-notice");
      if (nb) nb.style.display = "none";
    } else {
      toast(res.message || "Update gagal.", "err");
      if (btn) {
        btn.disabled = false;
        btn.textContent = "Update Sekarang (1-Klik)";
      }
    }
  } catch (e) {
    toast(e.message, "err");
    if (btn) {
      btn.disabled = false;
      btn.textContent = "Update Sekarang (1-Klik)";
    }
  }
}

async function checkForUpdates() {
  try {
    const info = await api("/api/update-check");
    if (!info || !info.update_available) return;
    const tagVer = info.remote_version && info.remote_version !== info.local_version
      ? `v${info.remote_version}`
      : (info.remote_sha || "new");
    const btn = $("#btn-update-notice");
    if (btn) {
      btn.textContent = `Update Available (${tagVer})`;
      btn.style.display = "inline-flex";
      btn.onclick = () => showUpdateModal(info);
    }
    const banner = $("#global-update-banner");
    if (banner) {
      banner.style.display = "block";
      banner.innerHTML = `<div class="card" style="border-color:#f59e0b;background:rgba(245,158,11,0.12);margin-bottom:14px;display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap">
        <div>
          <b>Update Baru Tersedia (${esc(info.local_sha || "v" + info.local_version)} → ${esc(tagVer)})</b>
          <div class="muted">${esc(info.remote_message || "New features & improvements available on GitHub.")} · Data lokal kamu tetap aman.</div>
        </div>
        <div class="btn-row-tight">
          ${info.can_self_update ? `<button class="btn btn-sm" id="btn-apply-update-now" style="background:#f59e0b;color:#111827;font-weight:700">Update Sekarang (1-Klik)</button>` : ""}
          <button class="btn btn-ghost btn-sm" id="btn-qs-update-guide">Cara Update</button>
          <a class="btn btn-ghost btn-sm" href="${esc(info.repo_url)}" target="_blank" rel="noopener">GitHub ↗</a>
          <button class="btn btn-ghost btn-xs" id="btn-qs-update-dismiss" title="Tutup">✕</button>
        </div>
      </div>`;
      const applyBtn = $("#btn-apply-update-now");
      if (applyBtn) applyBtn.onclick = applySelfUpdate;
      const guideBtn = $("#btn-qs-update-guide");
      if (guideBtn) guideBtn.onclick = () => showUpdateModal(info);
      const disBtn = $("#btn-qs-update-dismiss");
      if (disBtn) disBtn.onclick = () => { banner.style.display = "none"; };
    }
  } catch {
    // Silent when offline or git unavailable
  }
}

(async function boot() {
  bindEvents();
  await refreshWorkspace();
  await loadTopologies();
  await loadReports();
  await loadIconLibrary();
  await loadBackupBatches();
  if (state.topologies.length) {
    displayTopoAsset(state.topologies[0]);
  }
  checkForUpdates();
  setInterval(checkForUpdates, 30 * 60 * 1000);
})();
