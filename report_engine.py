"""White-label Technical Network Report Generator (Excel .xlsx + HTML + native ReportLab PDF).

Matches an enterprise as-built documentation layout (dark navy #002060 headers,
crimson #B91C1C chapter headings, cover page, executive summary KPIs, vector
topology diagram, device/port/VLAN/endpoint/findings tables, crimson page-number
footer box, and sign-off acceptance page) with ZERO hardcoded company logos,
client names, or credentials.
"""

from __future__ import annotations

import concurrent.futures
import html
import io
import json
import re
import shutil
import threading
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

import openpyxl
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from ssh_ops import discover_topology, poll_device_for_report
from storage import REPORTS_DIR, ensure_dirs, get_site_meta, get_workspace_snapshot
from topology_engine import export_topology_pdf_bytes, render_topology_svg, svg_to_png_bytes

_LOCK = threading.RLock()
META_FILE = REPORTS_DIR / "meta.json"

NAVY = "002060"
CRIMSON = "B91C1C"
ZEBRA = "F8FAFC"
BORDER_COLOR = "CBD5E1"
POE_BG = "FFFBEB"
POE_FG = "B45309"


def _esc(v: Any) -> str:
    return html.escape(str(v or ""), quote=True)


# ---------------------------------------------------------------------------
# Report Data Collection & Automated Technical Findings
# ---------------------------------------------------------------------------
def _generate_findings(devices: list[dict[str, Any]]) -> list[dict[str, str]]:
    findings: list[dict[str, str]] = []
    idx = 1

    def _add(scope: str, cat: str, sev: str, obs: str, rec: str) -> None:
        nonlocal idx
        findings.append(
            {
                "id": f"F-{idx:02d}",
                "scope": scope,
                "category": cat,
                "severity": sev,
                "observation": obs,
                "recommendation": rec,
            }
        )
        idx += 1

    for d in devices:
        hn = d.get("hostname") or d.get("ip")
        if d.get("poll_error"):
            _add(hn, "Reachability", "High", f"SSH live poll failed for {d.get('ip')}: {d['poll_error'][:140]}", "Verify SSH connectivity, credentials profile, firewall ACLs, or SNMP/console access.")
        pb = d.get("poe_budget") or {}
        avail = float(pb.get("available_w") or 0)
        used = float(pb.get("used_w") or 0)
        if avail > 0 and used / avail >= 0.8:
            pct = round((used / avail) * 100, 1)
            _add(hn, "PoE Capacity", "Medium", f"PoE utilization is high: {used:.1f}W / {avail:.0f}W ({pct}%).", "Monitor power headroom before adding more APs/CCTV cameras; plan higher PoE budget if expanding.")
        stp = (d.get("stp_mode") or "").lower()
        if stp in ("pvst", "ieee"):
            _add(hn, "Layer-2 STP", "Low", f"Device uses legacy STP mode '{d['stp_mode']}'.", "Standardize on Rapid-PVST+ or MSTP across the site and enable Root/BPDU Guard on access ports.")
        for p in d.get("ports") or []:
            if p.get("status") == "err-disabled":
                _add(f"{hn} {p['port']}", "Port Health", "High", f"Interface {p['port']} ({p.get('name','')}) is in err-disabled state.", "Check port security, BPDU guard, or link flap logs before re-enabling.")
            if p.get("status") == "connected" and "half" in (p.get("duplex") or "").lower():
                _add(f"{hn} {p['port']}", "Link Quality", "Medium", f"Interface {p['port']} negotiated half-duplex ({p.get('duplex')}/{p.get('speed')}).", "Inspect cable quality and verify speed/duplex auto-negotiation on both ends.")
        for ep in d.get("endpoints") or []:
            if ep.get("category") == "Hub/Switch":
                _add(f"{hn} {ep['local_port']}", "Asset Hygiene", "Low", f"Multi-MAC device detected on access port {ep['local_port']} ({ep.get('vendor','')}) without CDP/LLDP.", "Audit whether an unmanaged switch or mini-hub is attached and document it.")

    if not findings:
        _add("All Scoped Devices", "Baseline Check", "Info", "No critical anomalies detected during automated inspection.", "Continue routine config backups and periodic capacity reviews.")
    return findings


def _collect_report_data(
    site_code: str = "",
    ips: list[str] | None = None,
    mode: str = "live",
    layout: str = "blueprint",
    include_aps: bool = True,
    include_endpoints: bool = True,
    creds: dict[str, Any] | None = None,
    profile_id: str | None = None,
) -> dict[str, Any]:
    ws = get_workspace_snapshot()
    sc = (site_code or "").strip().upper()
    smeta = get_site_meta(sc) if sc else {"code": "ALL", "name": "All Sites"}

    ws_devs = [d for d in ws["devices"] if not sc or d.get("site_code", "").upper() == sc]
    selected_ips = [x.strip() for x in (ips or []) if x and x.strip()]
    if selected_ips:
        ip_set = set(selected_ips)
        ws_devs = [d for d in ws_devs if d.get("ip") in ip_set]
        known = {d["ip"] for d in ws_devs}
        for ip in selected_ips:
            if ip not in known:
                ws_devs.append({"site_code": sc or "ADHOC", "hostname": ip, "ip": ip, "role": "Device", "device_type": "cisco_ios", "ssh_supported": True})

    if not ws_devs:
        raise ValueError("No devices found for the selected scope. Add/select at least 1 device.")

    devices_out: list[dict[str, Any]] = []
    cdp_lldp_rows: list[dict[str, Any]] = []
    port_rows: list[dict[str, Any]] = []
    vlan_rows: list[dict[str, Any]] = []
    endpoint_rows: list[dict[str, Any]] = []
    topo_nodes: dict[str, dict[str, Any]] = {}
    topo_links: list[dict[str, Any]] = []
    warnings: list[str] = []

    def _add_node(key: str, obj: dict[str, Any]) -> None:
        k = key.strip().lower()
        if not k:
            return
        if k in topo_nodes:
            for fld in ("ip", "model", "ios", "sn", "role", "icon", "vendor", "mac", "ports_summary", "poe_summary"):
                if not topo_nodes[k].get(fld) and obj.get(fld):
                    topo_nodes[k][fld] = obj[fld]
            return
        topo_nodes[k] = obj

    if mode == "live":
        ssh_targets = [d["ip"] for d in ws_devs if d.get("ssh_supported", True)]
        polled: dict[str, dict[str, Any]] = {}
        if ssh_targets:
            with concurrent.futures.ThreadPoolExecutor(max_workers=10) as ex:
                futs = {ip: ex.submit(poll_device_for_report, ip, creds, profile_id) for ip in ssh_targets}
                for ip, fut in futs.items():
                    polled[ip] = fut.result()

        seen_vids: set[tuple[str, str]] = set()
        for d in ws_devs:
            ip = d["ip"]
            pr = polled.get(ip)
            if pr and pr["ok"]:
                merged = {
                    **d,
                    "hostname": pr["hostname"],
                    "model": pr["model"] or d.get("model", ""),
                    "ios": pr["ios"] or d.get("ios", ""),
                    "sn": pr["sn"] or d.get("sn", ""),
                    "device_type": pr["device_type"],
                    "uptime": pr["uptime"],
                    "stp_mode": pr["stp_mode"],
                    "poe_budget": pr["poe_budget"],
                    "ports_summary": pr["ports_summary"],
                    "poe_summary": pr["poe_summary"],
                    "ports": pr["ports"],
                    "neighbors": pr["neighbors"],
                    "endpoints": pr["endpoints"],
                    "remarks": d.get("remarks", "") or "Verified via Live SSH",
                }
                devices_out.append(merged)
                _add_node(merged["hostname"], {
                    "id": merged["hostname"],
                    "hostname": merged["hostname"],
                    "ip": ip,
                    "model": merged["model"],
                    "ios": merged["ios"],
                    "sn": merged["sn"],
                    "role": merged["role"],
                    "icon": merged.get("icon", ""),
                    "ports_summary": merged["ports_summary"],
                    "poe_summary": merged["poe_summary"],
                })
                for nb in pr["neighbors"]:
                    r_icon = nb.get("remote_icon", "")
                    is_ap = r_icon in ("aruba-ap", "aruba-ap-off") or bool(re.search(r"-AP\d+", nb["remote_name"], re.I))
                    if is_ap and not include_aps:
                        continue
                    cdp_lldp_rows.append({
                        "switch": f"{merged['hostname']} ({merged['model']})",
                        "ip_sn": f"{ip} / {merged['sn'] or '-'}",
                        "cdp": f"{nb['remote_name']} {nb['remote_model']} [{nb['local_port']} -> {nb['remote_port']}]" if nb["protocol"] == "CDP" else "",
                        "lldp": f"{nb['remote_name']} {nb['remote_model']} [{nb['local_port']} -> {nb['remote_port']}]" if nb["protocol"] != "CDP" else "",
                    })
                    _add_node(nb["remote_name"], {
                        "id": nb["remote_name"],
                        "hostname": nb["remote_name"],
                        "ip": nb["remote_ip"],
                        "model": nb["remote_model"],
                        "vendor": nb.get("vendor", ""),
                        "role": "Access Point" if is_ap else "Switch",
                        "icon": r_icon,
                    })
                    topo_links.append({
                        "from": merged["hostname"],
                        "to": nb["remote_name"],
                        "port_a": nb["local_port"],
                        "port_b": nb["remote_port"],
                        "vlan": nb.get("vlan", ""),
                        "poe_watts": nb.get("poe_watts", ""),
                        "label": nb["protocol"],
                        "category": "AP" if is_ap else "CDP/LLDP",
                    })
                    if is_ap:
                        endpoint_rows.append({
                            "site_code": merged["site_code"],
                            "category": "AP",
                            "label": nb["remote_name"],
                            "ip": nb["remote_ip"] or "-",
                            "mac": "-",
                            "vendor": nb.get("vendor", "Wi-Fi AP"),
                            "switch": merged["hostname"],
                            "port": nb["local_port"],
                            "vlan": nb.get("vlan", ""),
                            "speed": "-",
                            "poe_watts": nb.get("poe_watts", ""),
                            "status": "Online",
                        })
                for p in pr["ports"]:
                    port_rows.append({
                        "site_code": merged["site_code"],
                        "switch": merged["hostname"],
                        "port": p["port"],
                        "name": p.get("name", ""),
                        "status": p["status"],
                        "vlan": p.get("vlan", ""),
                        "duplex_speed": f"{p.get('duplex','-')}/{p.get('speed','-')}",
                        "media": p.get("media", ""),
                        "poe_watts": p.get("poe_watts", ""),
                        "device_type_tag": p.get("device_type_tag", ""),
                        "neighbor_summary": p.get("neighbor_summary", ""),
                    })
                if include_endpoints:
                    for ep in pr["endpoints"]:
                        is_ap = ep["icon"] in ("aruba-ap", "aruba-ap-off")
                        if is_ap and not include_aps:
                            continue
                        nid = f"{merged['hostname']}__{ep['local_port']}"
                        _add_node(nid, {
                            "id": nid,
                            "hostname": ep["label"],
                            "ip": "",
                            "mac": ep["mac"],
                            "vendor": f"{ep['category']} · {ep['vendor']}".strip(" ·"),
                            "role": ep["category"],
                            "icon": ep["icon"],
                        })
                        topo_links.append({
                            "from": merged["hostname"],
                            "to": nid,
                            "port_a": ep["local_port"],
                            "port_b": "",
                            "vlan": ep["vlan"],
                            "poe_watts": ep["poe_watts"],
                            "label": ep["speed"],
                            "category": ep["category"],
                        })
                        endpoint_rows.append({
                            "site_code": merged["site_code"],
                            "category": ep["category"],
                            "label": ep["label"],
                            "ip": "-",
                            "mac": ep["mac"] or "-",
                            "vendor": ep["vendor"] or "-",
                            "switch": merged["hostname"],
                            "port": ep["local_port"],
                            "vlan": ep["vlan"],
                            "speed": ep["speed"],
                            "poe_watts": ep["poe_watts"],
                            "status": "Connected",
                        })
                for lv in pr["vlans"]:
                    key = (merged["site_code"], lv["vlan_id"])
                    if key in seen_vids:
                        continue
                    seen_vids.add(key)
                    ws_v = next((v for v in ws["vlans"].get(merged["site_code"], []) if str(v["vlan_id"]) == lv["vlan_id"]), None)
                    vlan_rows.append({
                        "site_code": merged["site_code"],
                        "vlan_id": f"VLAN {lv['vlan_id']}",
                        "name": (ws_v or {}).get("name") or lv["name"],
                        "cidr": (ws_v or {}).get("cidr") or "-",
                        "mask": (ws_v or {}).get("mask") or "-",
                        "gateway": (ws_v or {}).get("gateway") or "-",
                        "usable_range": (ws_v or {}).get("usable_range") or "-",
                        "status": lv["status"],
                        "remarks": (ws_v or {}).get("remarks") or "Discovered live",
                    })
            else:
                err_msg = pr["error"] if pr else "Non-SSH / skipped"
                if pr:
                    warnings.append(f"{d['hostname']} ({ip}): {err_msg}")
                devices_out.append({
                    **d,
                    "uptime": "-",
                    "stp_mode": "-",
                    "poe_budget": {"available_w": 0.0, "used_w": 0.0, "remaining_w": 0.0},
                    "ports_summary": "-",
                    "poe_summary": "-",
                    "ports": [],
                    "neighbors": [],
                    "endpoints": [],
                    "poll_error": pr["error"] if pr else "",
                    "remarks": d.get("remarks", "") or err_msg,
                })
                _add_node(d["hostname"], {
                    "id": d["hostname"],
                    "hostname": d["hostname"],
                    "ip": ip,
                    "model": d.get("model", ""),
                    "ios": d.get("ios", ""),
                    "sn": d.get("sn", ""),
                    "role": d.get("role", ""),
                    "icon": d.get("icon", ""),
                })
    else:
        selected_hns = {d["hostname"].lower() for d in ws_devs}
        for d in ws_devs:
            devices_out.append({
                **d,
                "uptime": "-",
                "stp_mode": "-",
                "poe_budget": {"available_w": 0.0, "used_w": 0.0, "remaining_w": 0.0},
                "ports_summary": "-",
                "poe_summary": "-",
                "ports": [],
                "neighbors": [],
                "endpoints": [],
            })
            _add_node(d["hostname"], {
                "id": d["hostname"],
                "hostname": d["hostname"],
                "ip": d.get("ip", ""),
                "model": d.get("model", ""),
                "ios": d.get("ios", ""),
                "sn": d.get("sn", ""),
                "role": d.get("role", ""),
                "icon": d.get("icon", ""),
            })
        for lk in ws["links"]:
            if sc and lk.get("site_code", "").upper() != sc:
                continue
            da = re.sub(r"\s*\([^)]*\)", "", lk.get("device_a", "")).strip()
            db = re.sub(r"\s*\([^)]*\)", "", lk.get("device_b", "")).strip()
            if selected_ips and da.lower() not in selected_hns and db.lower() not in selected_hns:
                continue
            _add_node(da, {"id": da, "hostname": da, "ip": "", "model": "", "role": "Switch"})
            _add_node(db, {"id": db, "hostname": db, "ip": "", "model": "", "role": "Switch"})
            topo_links.append({
                "from": da,
                "to": db,
                "port_a": lk.get("port_a", ""),
                "port_b": lk.get("port_b", ""),
                "label": lk.get("media", ""),
                "category": lk.get("category", ""),
            })
            cdp_lldp_rows.append({
                "switch": da,
                "ip_sn": lk.get("site_code", ""),
                "cdp": f"{db} [{lk.get('port_a','')} -> {lk.get('port_b','')}]",
                "lldp": "",
            })
            port_rows.append({
                "site_code": lk.get("site_code", ""),
                "switch": da,
                "port": lk.get("port_a", ""),
                "name": lk.get("description", ""),
                "status": "documented",
                "vlan": "-",
                "duplex_speed": lk.get("media", ""),
                "media": lk.get("media", ""),
                "poe_watts": "",
                "device_type_tag": lk.get("category", ""),
                "neighbor_summary": f"{db} [{lk.get('port_b','')}]",
            })
        if include_aps:
            for ap in ws.get("access_points", []):
                if sc and ap.get("site_code", "").upper() != sc:
                    continue
                sw_n = ap.get("switch", "")
                if selected_ips and sw_n.lower() not in selected_hns:
                    continue
                ap_n = ap.get("name", "")
                poe_raw = str(ap.get("poe", "")).replace("W", "").strip()
                is_off = "off" in str(ap.get("status", "")).lower() or "down" in str(ap.get("status", "")).lower()
                _add_node(ap_n, {
                    "id": ap_n,
                    "hostname": ap_n,
                    "ip": ap.get("ip", ""),
                    "model": ap.get("model", "Access Point"),
                    "vendor": "Wi-Fi AP",
                    "role": "Access Point",
                    "icon": "aruba-ap-off" if is_off else "aruba-ap",
                })
                if sw_n:
                    topo_links.append({
                        "from": sw_n,
                        "to": ap_n,
                        "port_a": ap.get("port", ""),
                        "port_b": "eth0",
                        "label": ap.get("speed", ""),
                        "poe_watts": poe_raw if poe_raw.replace(".", "", 1).isdigit() else "",
                        "category": "AP",
                    })
                endpoint_rows.append({
                    "site_code": ap.get("site_code", ""),
                    "category": "AP",
                    "label": ap_n,
                    "ip": ap.get("ip", "-"),
                    "mac": ap.get("mac", "-"),
                    "vendor": ap.get("model", "Wi-Fi AP"),
                    "switch": sw_n,
                    "port": ap.get("port", ""),
                    "vlan": "-",
                    "speed": ap.get("speed", ""),
                    "poe_watts": poe_raw if poe_raw.replace(".", "", 1).isdigit() else "",
                    "status": ap.get("status", "Online"),
                })

    scoped_sites = {d.get("site_code", "").upper() for d in devices_out if d.get("site_code")}
    if sc:
        scoped_sites.add(sc)
    existing_vk = {(v["site_code"], v["vlan_id"]) for v in vlan_rows}
    for ssc in sorted(scoped_sites):
        for v in ws["vlans"].get(ssc, []):
            vid_lbl = f"VLAN {v['vlan_id']}"
            if (ssc, vid_lbl) not in existing_vk:
                vlan_rows.append({
                    "site_code": ssc,
                    "vlan_id": vid_lbl,
                    "name": v.get("name", ""),
                    "cidr": v.get("cidr", "-"),
                    "mask": v.get("mask", "-"),
                    "gateway": v.get("gateway", "-"),
                    "usable_range": v.get("usable_range", "-"),
                    "status": v.get("status", "up"),
                    "remarks": v.get("remarks", ""),
                })
    vlan_rows.sort(key=lambda r: (r["site_code"], int(re.sub(r"\D+", "", r["vlan_id"]) or 0)))

    if selected_ips and len(ws_devs) == 1:
        scope_label = f"{devices_out[0]['hostname']} ({devices_out[0]['ip']})"
        scope_slug = re.sub(r"[^A-Za-z0-9_-]+", "_", devices_out[0]["hostname"])
    elif sc:
        scope_label = f"{smeta.get('name', sc)} ({sc})"
        scope_slug = re.sub(r"[^A-Za-z0-9_-]+", "_", f"{sc}_{smeta.get('name', '')}")
    else:
        scope_label = "All Sites"
        scope_slug = "All_Sites"

    topo_nodes_list = list(topo_nodes.values())
    topo_svg = render_topology_svg(
        title=f"{scope_label} — Network Topology",
        nodes=topo_nodes_list,
        links=topo_links,
        theme="light",
        layout=layout,
    )
    findings = _generate_findings(devices_out)
    return {
        "scope_label": scope_label,
        "scope_slug": scope_slug.strip("_") or "Report",
        "site_code": sc,
        "mode": mode,
        "devices": devices_out,
        "cdp_lldp_rows": cdp_lldp_rows,
        "port_rows": port_rows,
        "vlan_rows": vlan_rows,
        "endpoint_rows": endpoint_rows,
        "findings": findings,
        "topo_nodes": topo_nodes_list,
        "topo_links": topo_links,
        "topo_svg": topo_svg,
        "node_count": len(topo_nodes_list),
        "link_count": len(topo_links),
        "warnings": warnings,
    }


# ---------------------------------------------------------------------------
# Excel Builder (.xlsx) — Navy #002060 corporate style, zero logos
# ---------------------------------------------------------------------------
def _style_sheet(ws, headers: list[str], rows: list[list[Any]], widths: list[int] | None = None) -> None:
    hdr_fill = PatternFill(start_color=NAVY, end_color=NAVY, fill_type="solid")
    hdr_font = Font(name="Arial", size=10, bold=True, color="FFFFFF")
    body_font = Font(name="Arial", size=9.5, color="0F172A")
    zebra_fill = PatternFill(start_color=ZEBRA, end_color=ZEBRA, fill_type="solid")
    poe_fill = PatternFill(start_color=POE_BG, end_color=POE_BG, fill_type="solid")
    poe_font = Font(name="Arial", size=9.5, bold=True, color=POE_FG)
    thin = Side(border_style="thin", color=BORDER_COLOR)
    border = Border(left=thin, right=thin, top=thin, bottom=thin)

    for c_idx, h in enumerate(headers, start=1):
        cell = ws.cell(1, c_idx, h)
        cell.fill = hdr_fill
        cell.font = hdr_font
        cell.border = border
        cell.alignment = Alignment(horizontal="center" if c_idx == 1 else "left", vertical="center", wrap_text=True)
    ws.row_dimensions[1].height = 24

    for r_idx, row in enumerate(rows, start=2):
        is_zebra = (r_idx % 2 == 1)
        for c_idx, val in enumerate(row, start=1):
            cell = ws.cell(r_idx, c_idx, val)
            cell.font = body_font
            cell.border = border
            cell.alignment = Alignment(vertical="center", wrap_text=True)
            if isinstance(val, str) and "W" in val and ("PoE" not in val and re.match(r"^\d+(\.\d+)?W$", val.strip())):
                cell.fill = poe_fill
                cell.font = poe_font
            elif is_zebra:
                cell.fill = zebra_fill

    ws.freeze_panes = "A2"
    ws.auto_filter.ref = f"A1:{get_column_letter(max(1, len(headers)))}{max(1, len(rows)+1)}"
    ws.page_setup.orientation = ws.ORIENTATION_LANDSCAPE
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    ws.sheet_properties.pageSetUpPr.fitToPage = True

    for c_idx, h in enumerate(headers, start=1):
        if widths and c_idx - 1 < len(widths):
            ws.column_dimensions[get_column_letter(c_idx)].width = widths[c_idx - 1]
        else:
            max_len = len(str(h))
            for r in rows[:200]:
                if c_idx - 1 < len(r):
                    max_len = max(max_len, len(str(r[c_idx - 1] or "")))
            ws.column_dimensions[get_column_letter(c_idx)].width = min(max(12, max_len + 3), 46)


def _build_excel_report(data: dict[str, Any], meta: dict[str, str], out_path: Path) -> None:
    wb = openpyxl.Workbook()

    ws0 = wb.active
    ws0.title = "Executive_Summary"
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M")
    poe_total = round(sum(float((d.get("poe_budget") or {}).get("used_w") or 0) for d in data["devices"]), 1)
    summary_rows = [
        ["Project Title", meta["project_title"]],
        ["Organization", meta["organization"]],
        ["Scope", data["scope_label"]],
        ["Data Source", "Live SSH Auto-Discovery" if data["mode"] == "live" else "Saved Workspace Data"],
        ["Author", meta["author"]],
        ["Document Version", meta["doc_version"]],
        ["Generated At", now_str],
        ["Total Devices", len(data["devices"])],
        ["Total Ports Documented", len(data["port_rows"])],
        ["Total VLANs / Subnets", len(data["vlan_rows"])],
        ["Total Endpoints & APs", len(data["endpoint_rows"])],
        ["Total Topology Nodes / Links", f"{data['node_count']} nodes / {data['link_count']} links"],
        ["Total PoE Draw (Reported)", f"{poe_total}W" if poe_total > 0 else "-"],
        ["Technical Findings", len(data["findings"])],
    ]
    _style_sheet(ws0, ["Property", "Value"], summary_rows, widths=[32, 62])

    ws1 = wb.create_sheet("Device_Inventory")
    dev_rows = [
        [
            d.get("site_code", ""),
            d.get("role", ""),
            d.get("hostname", ""),
            d.get("ip", ""),
            d.get("model", ""),
            d.get("sn", ""),
            d.get("ios", ""),
            d.get("device_type", ""),
            d.get("uptime", ""),
            d.get("stp_mode", ""),
            " | ".join(x for x in (d.get("ports_summary", ""), d.get("poe_summary", "").replace("⚡", "")) if x and x != "-"),
            d.get("remarks", ""),
        ]
        for d in data["devices"]
    ]
    _style_sheet(ws1, ["Site", "Role", "Hostname", "Management IP", "Model", "Serial Number", "OS / Version", "Driver", "Uptime", "STP Mode", "Ports / PoE", "Remarks"], dev_rows)

    ws2 = wb.create_sheet("Switch_CDP_LLDP")
    cdp_rows = [[r["switch"], r["ip_sn"], r["cdp"], r["lldp"]] for r in data["cdp_lldp_rows"]]
    _style_sheet(ws2, ["Switch", "IP / S/N", "CDP", "LLDP / MNDP"], cdp_rows, widths=[34, 28, 48, 48])

    ws3 = wb.create_sheet("Port_Mapping")
    pm_rows = [
        [
            r["site_code"],
            r["switch"],
            r["port"],
            r["name"],
            r["status"],
            r["vlan"],
            r["duplex_speed"],
            r["media"],
            f"{r['poe_watts']}W" if r.get("poe_watts") else "-",
            r["device_type_tag"],
            r["neighbor_summary"],
        ]
        for r in data["port_rows"]
    ]
    _style_sheet(ws3, ["Site", "Switch", "Port", "Description", "Status", "VLAN", "Duplex / Speed", "Media", "PoE Draw", "Device Type", "Peer / MAC (OUI)"], pm_rows)

    ws4 = wb.create_sheet("VLAN_IP_Subnet")
    vl_rows = [
        [r["site_code"], r["vlan_id"], r["name"], r["cidr"], r["mask"], r["gateway"], r["usable_range"], r["status"], r["remarks"]]
        for r in data["vlan_rows"]
    ]
    _style_sheet(ws4, ["Site", "VLAN ID", "VLAN Name", "Network CIDR", "Subnet Mask", "Gateway (SVI)", "Usable Host Range", "Status", "Remarks"], vl_rows)

    ws5 = wb.create_sheet("Endpoints_and_APs")
    ep_rows = [
        [
            r["site_code"],
            r["category"],
            r["label"],
            r["ip"],
            r["mac"],
            r["vendor"],
            r["switch"],
            r["port"],
            r["vlan"],
            r["speed"],
            f"{r['poe_watts']}W" if r.get("poe_watts") else "-",
            r["status"],
        ]
        for r in data["endpoint_rows"]
    ]
    _style_sheet(ws5, ["Site", "Category", "Name / Label", "IP Address", "MAC Address", "OUI Vendor", "Switch", "Port", "VLAN", "Speed", "PoE Draw", "Status"], ep_rows)

    ws6 = wb.create_sheet("Technical_Findings")
    fd_rows = [[f["id"], f["scope"], f["category"], f["severity"], f["observation"], f["recommendation"]] for f in data["findings"]]
    _style_sheet(ws6, ["ID", "Scope", "Category", "Severity", "Verified Observation", "Recommended Action"], fd_rows, widths=[8, 22, 16, 12, 48, 48])

    wb.save(out_path)


# ---------------------------------------------------------------------------
# Native ReportLab PDF Builder — Instant (<1s), Zero Logo, Vector Topology
# ---------------------------------------------------------------------------
def _make_topology_drawing(nodes: list[dict[str, Any]], links: list[dict[str, Any]], width: float = 760, height: float = 355):
    from reportlab.graphics.shapes import Drawing, Line, Rect, String
    from reportlab.lib import colors

    d = Drawing(width, height)
    d.add(Rect(0, 0, width, height, fillColor=colors.HexColor("#FFFFFF"), strokeColor=colors.HexColor("#CBD5E1"), strokeWidth=1, rx=6, ry=6))

    # Categorize into 4 clean visual rows
    layer_map = {
        "cloud-wan": 0, "isp-modem": 0, "sdwan-box": 0, "router-box": 0, "firewall-box": 0, "vpn-gw": 0, "loadbalancer-box": 0, "wlc-box": 0,
        "sw-core": 1,
        "sw-l2": 2, "sw-instanton": 2, "sw-cctv": 2, "server-box": 2,
    }
    row_colors = {
        0: ("#0369A1", "#E0F2FE"),  # WAN/Edge
        1: ("#1E3A8A", "#DBEAFE"),  # Core
        2: ("#0F172A", "#E2E8F0"),  # Switch
    }
    ep_colors = {
        "aruba-ap": ("#0D9488", "#CCFBF1"),
        "aruba-ap-off": ("#64748B", "#F1F5F9"),
        "cctv-cam": ("#B91C1C", "#FEE2E2"),
        "pc-workstation": ("#0284C7", "#E0F2FE"),
        "ip-phone": ("#4F46E5", "#E0E7FF"),
        "printer-box": ("#475569", "#F1F5F9"),
        "endpoint-generic": ("#64748B", "#F1F5F9"),
    }

    layers: dict[int, list[dict[str, Any]]] = {0: [], 1: [], 2: [], 3: []}
    by_id: dict[str, dict[str, Any]] = {}
    for raw in nodes:
        ic = (raw.get("icon") or "sw-l2").strip()
        lyr = layer_map.get(ic, 3)
        obj = {**raw, "icon": ic, "layer": lyr, "x": 0.0, "y": 0.0, "bw": 84.0, "bh": 34.0}
        if lyr == 3:
            obj["bw"], obj["bh"] = 66.0, 26.0
        elif lyr in (1, 2):
            obj["bw"], obj["bh"] = 112.0, 42.0
        layers[lyr].append(obj)
        by_id[str(obj.get("id") or "").lower()] = obj
        by_id[str(obj.get("hostname") or "").lower()] = obj

    active_layers = [k for k in (0, 1, 2, 3) if layers[k]]
    top_y = height - 26
    bot_y = 44
    span = max(80.0, top_y - bot_y)
    # Assign coordinates (wrapping Layer 3 into 2 rows if > 10 endpoints)
    for idx_l, lyr in enumerate(active_layers):
        items = layers[lyr]
        if len(active_layers) == 1:
            cy = (top_y + bot_y) / 2
        else:
            cy = top_y - (span * idx_l / (len(active_layers) - 1))
        if lyr == 3 and len(items) > 10:
            half = (len(items) + 1) // 2
            sub_rows = [(items[:half], cy + 20), (items[half:], cy - 18)]
        else:
            sub_rows = [(items, cy)]
        for row_items, ry in sub_rows:
            cnt = len(row_items)
            usable = width - 48
            gap = usable / max(cnt, 1)
            for j, obj in enumerate(row_items):
                obj["x"] = 24 + gap * (j + 0.5)
                obj["y"] = ry
                if cnt > 9:
                    obj["bw"] = min(obj["bw"], gap - 6)

    def _find(ref: str):
        k = (ref or "").strip().lower()
        return by_id.get(k) or by_id.get(re.sub(r"\s*\([^)]*\)", "", k).strip())

    # Links behind boxes
    for lk in links:
        a = _find(lk.get("from", ""))
        b = _find(lk.get("to", ""))
        if not a or not b or a is b:
            continue
        poe_w = str(lk.get("poe_watts") or "").strip()
        is_poe = False
        try:
            is_poe = float(poe_w) > 0
        except ValueError:
            is_poe = False
        stroke = colors.HexColor("#D97706" if is_poe else ("#2563EB" if a["layer"] <= 1 or b["layer"] <= 1 else "#0D9488"))
        d.add(Line(a["x"], a["y"], b["x"], b["y"], strokeColor=stroke, strokeWidth=1.1 if is_poe else 0.75))
        mx, my = (a["x"] + b["x"]) / 2, (a["y"] + b["y"]) / 2
        if is_poe:
            lbl = f"{poe_w}W"
            d.add(Rect(mx - 14, my - 4.5, 28, 9, fillColor=colors.HexColor("#FFFBEB"), strokeColor=colors.HexColor("#D97706"), strokeWidth=0.5, rx=2, ry=2))
            d.add(String(mx, my - 2.3, lbl, fontSize=5.2, fontName="Helvetica-Bold", fillColor=colors.HexColor("#B45309"), textAnchor="middle"))

    # Nodes
    for lyr in active_layers:
        for obj in layers[lyr]:
            bw, bh = obj["bw"], obj["bh"]
            x0, y0 = obj["x"] - bw / 2, obj["y"] - bh / 2
            if lyr == 3:
                bd_hex, bg_hex = ep_colors.get(obj["icon"], ("#64748B", "#F1F5F9"))
            else:
                bd_hex, bg_hex = row_colors.get(lyr, ("#0F172A", "#E2E8F0"))
            d.add(Rect(x0, y0, bw, bh, fillColor=colors.HexColor(bg_hex), strokeColor=colors.HexColor(bd_hex), strokeWidth=1.1, rx=4, ry=4))
            hn = str(obj.get("hostname") or "")[:20]
            if lyr == 3:
                d.add(String(obj["x"], obj["y"] + 2.5, hn[:14], fontSize=5.4, fontName="Helvetica-Bold", fillColor=colors.HexColor("#0F172A"), textAnchor="middle"))
                sub = str(obj.get("vendor") or obj.get("mac") or "")[:16]
                d.add(String(obj["x"], obj["y"] - 6.0, sub, fontSize=4.6, fontName="Helvetica", fillColor=colors.HexColor(bd_hex), textAnchor="middle"))
            else:
                d.add(String(obj["x"], obj["y"] + 9.0, hn, fontSize=6.6, fontName="Helvetica-Bold", fillColor=colors.HexColor(bd_hex), textAnchor="middle"))
                ip_s = str(obj.get("ip") or "")
                hw_s = " | ".join(x for x in (str(obj.get("model") or "")[:14], str(obj.get("ios") or "")[:11]) if x)
                poe_s = str(obj.get("poe_summary") or "").replace("⚡", "")[:24]
                if ip_s:
                    d.add(String(obj["x"], obj["y"] + 0.5, ip_s, fontSize=5.6, fontName="Helvetica-Bold", fillColor=colors.HexColor("#1D4ED8"), textAnchor="middle"))
                if hw_s:
                    d.add(String(obj["x"], obj["y"] - 7.5, hw_s, fontSize=4.8, fontName="Helvetica", fillColor=colors.HexColor("#334155"), textAnchor="middle"))
                if poe_s:
                    d.add(String(obj["x"], obj["y"] - 15.0, poe_s, fontSize=4.8, fontName="Helvetica-Bold", fillColor=colors.HexColor("#B45309"), textAnchor="middle"))

    # Compact legend strip at bottom
    d.add(Rect(10, 8, width - 20, 20, fillColor=colors.HexColor("#F8FAFC"), strokeColor=colors.HexColor("#CBD5E1"), strokeWidth=0.6, rx=3, ry=3))
    legend = [
        (24, "#1E3A8A", "Core Switch"),
        (115, "#0F172A", "Access Switch"),
        (215, "#0D9488", "Wi-Fi AP"),
        (295, "#B91C1C", "CCTV Camera"),
        (390, "#0284C7", "PC / Client"),
        (475, "#4F46E5", "IP Phone"),
        (555, "#475569", "Printer"),
        (630, "#D97706", "PoE Powered Link (W)"),
    ]
    for lx, col, txt in legend:
        d.add(Rect(lx, 14, 8, 8, fillColor=colors.HexColor(col), strokeWidth=0, rx=1.5, ry=1.5))
        d.add(String(lx + 12, 15.5, txt, fontSize=6.2, fontName="Helvetica-Bold", fillColor=colors.HexColor("#334155")))
    return d


def _build_pdf_report(data: dict[str, Any], meta: dict[str, str], out_path: Path) -> tuple[bool, str]:
    try:
        from reportlab.lib import colors
        from reportlab.lib.pagesizes import A4, landscape
        from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
        from reportlab.lib.units import mm
        from reportlab.platypus import PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
    except ImportError as e:
        return False, f"reportlab not installed ({e})"

    now_str = datetime.now().strftime("%Y-%m-%d %H:%M")
    poe_total = round(sum(float((d.get("poe_budget") or {}).get("used_w") or 0) for d in data["devices"]), 1)
    page_w, page_h = landscape(A4)
    navy = colors.HexColor(f"#{NAVY}")
    crimson = colors.HexColor(f"#{CRIMSON}")
    zebra = colors.HexColor(f"#{ZEBRA}")
    border_c = colors.HexColor(f"#{BORDER_COLOR}")
    poe_bg = colors.HexColor(f"#{POE_BG}")
    poe_fg = colors.HexColor(f"#{POE_FG}")

    def _draw_footer(canvas, doc):
        if doc.page == 1:
            # Cover page top navy bar
            canvas.saveState()
            canvas.setFillColor(navy)
            canvas.rect(0, page_h - 10 * mm, page_w, 10 * mm, fill=1, stroke=0)
            canvas.setFillColor(crimson)
            canvas.rect(0, page_h - 11.8 * mm, page_w, 1.8 * mm, fill=1, stroke=0)
            canvas.restoreState()
            return
        canvas.saveState()
        # Running footer line
        canvas.setStrokeColor(colors.HexColor("#94A3B8"))
        canvas.setLineWidth(0.6)
        canvas.line(14 * mm, 13 * mm, page_w - 30 * mm, 13 * mm)
        canvas.setFont("Helvetica", 7.2)
        canvas.setFillColor(colors.HexColor("#475569"))
        canvas.drawString(14 * mm, 8.5 * mm, f"{meta['organization']} ({data['scope_label']}) — {meta['project_title']} — v{meta['doc_version']}")
        # Crimson page number box
        canvas.setFillColor(crimson)
        canvas.rect(page_w - 28 * mm, 5.5 * mm, 14 * mm, 9 * mm, fill=1, stroke=0)
        canvas.setFillColor(colors.white)
        canvas.setFont("Helvetica-Bold", 8)
        canvas.drawCentredString(page_w - 21 * mm, 8.5 * mm, str(doc.page - 1))
        canvas.restoreState()

    styles = getSampleStyleSheet()
    s_tag = ParagraphStyle("tag", parent=styles["Normal"], fontName="Helvetica-Bold", fontSize=8.5, textColor=navy, spaceAfter=8)
    s_cover_org = ParagraphStyle("c_org", parent=styles["Normal"], fontName="Helvetica-Bold", fontSize=28, textColor=crimson, leading=33, spaceAfter=6)
    s_cover_title = ParagraphStyle("c_tit", parent=styles["Normal"], fontName="Helvetica-Bold", fontSize=17, textColor=navy, leading=22, spaceAfter=14)
    s_cover_meta = ParagraphStyle("c_meta", parent=styles["Normal"], fontName="Helvetica", fontSize=10.5, textColor=colors.HexColor("#334155"), leading=16)
    s_chap = ParagraphStyle("chap", parent=styles["Heading1"], fontName="Helvetica-Bold", fontSize=16, textColor=crimson, spaceBefore=0, spaceAfter=6)
    s_sec = ParagraphStyle("sec", parent=styles["Heading2"], fontName="Helvetica-Bold", fontSize=10.5, textColor=navy, spaceBefore=8, spaceAfter=4)
    s_note = ParagraphStyle("note", parent=styles["Normal"], fontName="Helvetica", fontSize=7.5, textColor=colors.HexColor("#64748B"))
    s_cell = ParagraphStyle("cell", parent=styles["Normal"], fontName="Helvetica", fontSize=6.8, leading=8.5, textColor=colors.HexColor("#0F172A"))
    s_cell_b = ParagraphStyle("cellb", parent=s_cell, fontName="Helvetica-Bold")
    s_cell_poe = ParagraphStyle("cellp", parent=s_cell_b, textColor=poe_fg)
    s_hdr = ParagraphStyle("hdr", parent=styles["Normal"], fontName="Helvetica-Bold", fontSize=7.2, leading=9, textColor=colors.white)

    def _p(txt: Any, st=s_cell) -> Paragraph:
        return Paragraph(_esc(str(txt or "-").replace("⚡", "")), st)

    def _styled_tbl(headers: list[str], rows: list[list[Any]], col_widths: list[float], poe_cols: tuple[int, ...] = ()) -> Table:
        data_rows = [[_p(h, s_hdr) for h in headers]]
        for r in rows:
            cells = []
            for ci, val in enumerate(r):
                if ci in poe_cols and isinstance(val, str) and val not in ("", "-"):
                    cells.append(_p(val, s_cell_poe))
                else:
                    cells.append(_p(val, s_cell))
            data_rows.append(cells)
        if len(data_rows) == 1:
            data_rows.append([_p("(no records)") for _ in headers])
        t = Table(data_rows, colWidths=col_widths, repeatRows=1)
        cmds = [
            ("BACKGROUND", (0, 0), (-1, 0), navy),
            ("GRID", (0, 0), (-1, -1), 0.45, border_c),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("LEFTPADDING", (0, 0), (-1, -1), 4),
            ("RIGHTPADDING", (0, 0), (-1, -1), 4),
            ("TOPPADDING", (0, 0), (-1, -1), 3.2),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 3.2),
        ]
        for ri in range(1, len(data_rows)):
            if ri % 2 == 0:
                cmds.append(("BACKGROUND", (0, ri), (-1, ri), zebra))
            for pc in poe_cols:
                if ri - 1 < len(rows) and str(rows[ri - 1][pc] or "").strip() not in ("", "-"):
                    cmds.append(("BACKGROUND", (pc, ri), (pc, ri), poe_bg))
        t.setStyle(TableStyle(cmds))
        return t

    doc = SimpleDocTemplate(
        str(out_path),
        pagesize=landscape(A4),
        leftMargin=14 * mm,
        rightMargin=14 * mm,
        topMargin=14 * mm,
        bottomMargin=17 * mm,
        title=f"{meta['project_title']} — {data['scope_label']}",
        author=meta["author"],
    )

    story: list[Any] = []
    usable_w = page_w - 28 * mm

    # ---- COVER PAGE (Zero Logo) ----
    story.append(Spacer(1, 34 * mm))
    story.append(Paragraph("TECHNICAL AS-BUILT DOCUMENTATION  ·  CREDENTIAL-FREE REPORT", s_tag))
    story.append(Paragraph(_esc(meta["organization"]), s_cover_org))
    story.append(Paragraph(_esc(meta["project_title"]), s_cover_title))
    story.append(Spacer(1, 6 * mm))
    meta_tbl = Table(
        [
            [_p("Scope", s_cell_b), _p(data["scope_label"], s_cover_meta)],
            [_p("Data Source", s_cell_b), _p("Live SSH Auto-Discovery" if data["mode"] == "live" else "Saved Workspace Data", s_cover_meta)],
            [_p("Document Version", s_cell_b), _p(meta["doc_version"], s_cover_meta)],
            [_p("Generated At", s_cell_b), _p(now_str, s_cover_meta)],
            [_p("Prepared By", s_cell_b), _p(meta["author"], s_cover_meta)],
        ],
        colWidths=[130, usable_w - 130],
    )
    meta_tbl.setStyle(TableStyle([
        ("LINEBEFORE", (0, 0), (0, -1), 3.5, crimson),
        ("LEFTPADDING", (0, 0), (-1, -1), 10),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
    ]))
    story.append(meta_tbl)
    story.append(Spacer(1, 36 * mm))
    story.append(Paragraph("Generated by NetOps Studio  ·  White-Label Documentation (No Company Logo)", s_note))
    story.append(PageBreak())

    # ---- DOCUMENT CONTROL & CHAPTER 1 ----
    story.append(Paragraph("Document Control &amp; Chapter 1. Executive Summary", s_chap))
    kpi_data = [
        [
            _p(f"DEVICES\n{len(data['devices'])}", s_cell_b),
            _p(f"PORTS MAPPED\n{len(data['port_rows'])}", s_cell_b),
            _p(f"VLANS / SUBNETS\n{len(data['vlan_rows'])}", s_cell_b),
            _p(f"ENDPOINTS & APs\n{len(data['endpoint_rows'])}", s_cell_b),
            _p(f"PoE DRAW\n{f'{poe_total}W' if poe_total > 0 else '-'}", s_cell_poe),
            _p(f"FINDINGS\n{len(data['findings'])}", s_cell_b),
        ]
    ]
    kpi_tbl = Table(kpi_data, colWidths=[usable_w / 6.0] * 6)
    kpi_tbl.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), zebra),
        ("LINEABOVE", (0, 0), (-1, 0), 2.5, navy),
        ("BOX", (0, 0), (-1, -1), 0.5, border_c),
        ("INNERGRID", (0, 0), (-1, -1), 0.5, border_c),
        ("TOPPADDING", (0, 0), (-1, -1), 7),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
        ("LEFTPADDING", (0, 0), (-1, -1), 8),
    ]))
    story.append(kpi_tbl)
    story.append(Spacer(1, 4 * mm))

    story.append(Paragraph("1.1 Device Information Inventory", s_sec))
    dev_rows = [
        [
            d.get("site_code", ""),
            d.get("role", ""),
            d.get("hostname", ""),
            d.get("ip", ""),
            d.get("model", ""),
            d.get("sn", ""),
            d.get("ios", ""),
            d.get("stp_mode", ""),
            " | ".join(x for x in (d.get("ports_summary", ""), d.get("poe_summary", "").replace("⚡", "")) if x and x != "-"),
        ]
        for d in data["devices"]
    ]
    story.append(_styled_tbl(
        ["Site", "Role", "Hostname", "Mgmt IP", "Model / Type", "Serial No.", "OS / Version", "STP", "Ports / PoE"],
        dev_rows,
        [52, 72, 92, 68, 108, 72, 82, 46, usable_w - 592],
    ))
    story.append(PageBreak())

    # ---- CHAPTER 2: 3D ISOMETRIC TOPOLOGY (Exact match to Topology Studio, uncropped) ----
    story.append(Paragraph("Chapter 2. Network Design — Topology Diagram", s_chap))
    topo_flowable = None
    topo_caption_mode = "3D Isometric Network Topology"
    try:
        from reportlab.platypus import Image as RLImage

        png_bytes, img_w, img_h = svg_to_png_bytes(data["topo_svg"], target_max_px=2800)
        max_w = usable_w
        max_h = 415.0
        scale = min(max_w / float(img_w), max_h / float(img_h))
        topo_flowable = RLImage(io.BytesIO(png_bytes), width=img_w * scale, height=img_h * scale)
        topo_flowable.hAlign = "CENTER"
    except Exception:
        topo_flowable = _make_topology_drawing(data["topo_nodes"], data["topo_links"], width=usable_w, height=380)
        topo_caption_mode = "Vector Network Topology (fallback)"
    story.append(topo_flowable)
    story.append(Spacer(1, 3 * mm))
    story.append(Paragraph(f"Figure 1. {topo_caption_mode} — {_esc(data['scope_label'])} ({data['node_count']} nodes, {data['link_count']} links). Auto-classified via CDP/LLDP/MNDP + MAC OUI Vendor + PoE telemetry. (See standalone Landscape A3 Topology PDF for full zoomable sheet.)", s_note))
    story.append(PageBreak())

    # ---- CHAPTER 2.1 NEIGHBORS & 2.2 PORTS ----
    story.append(Paragraph("2.1 Neighbor Discovery Matrix (CDP / LLDP / MNDP)", s_sec))
    cdp_rows = [[r["switch"], r["ip_sn"], r["cdp"], r["lldp"]] for r in data["cdp_lldp_rows"]]
    story.append(_styled_tbl(["Switch", "IP / S/N", "CDP Neighbor", "LLDP / MNDP Neighbor"], cdp_rows, [155, 115, (usable_w - 270) / 2, (usable_w - 270) / 2]))

    story.append(Paragraph("2.2 Detailed Physical Port Allocation &amp; PoE Status", s_sec))
    pm_rows = [
        [
            r["switch"],
            r["port"],
            r["name"],
            r["status"],
            r["vlan"],
            r["duplex_speed"],
            f"{r['poe_watts']}W" if r.get("poe_watts") else "-",
            r["device_type_tag"],
            r["neighbor_summary"],
        ]
        for r in data["port_rows"]
    ]
    story.append(_styled_tbl(
        ["Switch", "Port", "Description", "Status", "VLAN", "Duplex/Speed", "PoE", "Type", "Peer / MAC (OUI)"],
        pm_rows,
        [82, 48, 108, 56, 36, 62, 42, 48, usable_w - 482],
        poe_cols=(6,),
    ))
    story.append(PageBreak())

    # ---- CHAPTER 3: VLANS, ENDPOINTS & FINDINGS ----
    story.append(Paragraph("Chapter 3. VLAN IPAM, Endpoints &amp; Technical Findings", s_chap))
    story.append(Paragraph("3.1 VLAN &amp; IP Subnet Configuration (IPAM)", s_sec))
    vl_rows = [
        [r["site_code"], r["vlan_id"], r["name"], r["cidr"], r["mask"], r["gateway"], r["status"], r["remarks"]]
        for r in data["vlan_rows"]
    ]
    story.append(_styled_tbl(
        ["Site", "VLAN", "Name", "CIDR", "Mask", "Gateway", "Status", "Remarks"],
        vl_rows,
        [54, 48, 118, 86, 78, 72, 44, usable_w - 500],
    ))

    story.append(Paragraph("3.2 Connected Endpoints &amp; Access Points (AP / CCTV / PC / Phone / Printer)", s_sec))
    ep_rows = [
        [
            r["category"],
            r["label"],
            r["ip"],
            r["mac"],
            r["vendor"],
            r["switch"],
            r["port"],
            r["vlan"],
            f"{r['poe_watts']}W" if r.get("poe_watts") else "-",
        ]
        for r in data["endpoint_rows"]
    ]
    story.append(_styled_tbl(
        ["Type", "Label / Name", "IP", "MAC", "OUI Vendor", "Switch", "Port", "VLAN", "PoE"],
        ep_rows,
        [54, 112, 68, 78, 110, 92, 50, 38, usable_w - 602],
        poe_cols=(8,),
    ))

    story.append(Paragraph("3.3 Technical Findings &amp; Operational Recommendations", s_sec))
    fd_rows = [[f["id"], f["scope"], f["category"], f["severity"], f["observation"], f["recommendation"]] for f in data["findings"]]
    story.append(_styled_tbl(
        ["ID", "Scope", "Category", "Severity", "Observation", "Recommended Action"],
        fd_rows,
        [38, 88, 76, 48, (usable_w - 250) / 2, (usable_w - 250) / 2],
    ))
    story.append(PageBreak())

    # ---- DOCUMENT ACCEPTANCE ----
    story.append(Paragraph("Document Acceptance", s_chap))
    acc_tbl = _styled_tbl(
        ["Information", "Value"],
        [
            ["Project Name", meta["project_title"]],
            ["Organization", meta["organization"]],
            ["Scope", data["scope_label"]],
            ["Version / Date", f"{meta['doc_version']} / {now_str}"],
            ["Status", "Final — Credential-Free Documentation"],
        ],
        [180, usable_w - 180],
    )
    story.append(acc_tbl)
    story.append(Spacer(1, 10 * mm))
    sign_data = [
        [
            Paragraph("<b>Prepared By</b><br/><br/>Name: ___________________________<br/>Role: Network Engineer<br/>Date: ____ / ____ / ______<br/>Signature:", s_cell),
            Paragraph("<b>Reviewed By</b><br/><br/>Name: ___________________________<br/>Role: Technical Lead<br/>Date: ____ / ____ / ______<br/>Signature:", s_cell),
        ],
        [
            Paragraph("<b>Acknowledged By</b><br/><br/>Name: ___________________________<br/>Role: IT Infrastructure<br/>Date: ____ / ____ / ______<br/>Signature:", s_cell),
            Paragraph("<b>Approved By</b><br/><br/>Name: ___________________________<br/>Role: IT Management<br/>Date: ____ / ____ / ______<br/>Signature:", s_cell),
        ],
    ]
    sign_tbl = Table(sign_data, colWidths=[usable_w / 2.0, usable_w / 2.0], rowHeights=[78, 78])
    sign_tbl.setStyle(TableStyle([
        ("GRID", (0, 0), (-1, -1), 0.7, colors.HexColor("#64748B")),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 12),
        ("TOPPADDING", (0, 0), (-1, -1), 10),
    ]))
    story.append(sign_tbl)

    doc.build(story, onFirstPage=_draw_footer, onLaterPages=_draw_footer)
    return True, ""


# ---------------------------------------------------------------------------
# White-Label HTML Builder (for browser preview with 3D isometric SVG)
# ---------------------------------------------------------------------------
def _build_report_html(data: dict[str, Any], meta: dict[str, str]) -> str:
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M")
    poe_total = round(sum(float((d.get("poe_budget") or {}).get("used_w") or 0) for d in data["devices"]), 1)

    dev_trs = "\n".join(
        f"<tr><td>{_esc(d.get('site_code'))}</td><td>{_esc(d.get('role'))}</td><td><b>{_esc(d.get('hostname'))}</b></td>"
        f"<td class='mono'>{_esc(d.get('ip'))}</td><td>{_esc(d.get('model') or '-')}</td><td class='mono'>{_esc(d.get('sn') or '-')}</td>"
        f"<td>{_esc(d.get('ios') or '-')}</td><td>{_esc(d.get('stp_mode') or '-')}</td>"
        f"<td>{_esc(' | '.join(x for x in (d.get('ports_summary',''), d.get('poe_summary','')) if x and x != '-'))}</td></tr>"
        for d in data["devices"]
    ) or "<tr><td colspan='9'>No devices</td></tr>"

    port_trs = "\n".join(
        f"<tr><td>{_esc(r['switch'])}</td><td class='mono'><b>{_esc(r['port'])}</b></td><td>{_esc(r['name'])}</td>"
        f"<td>{_esc(r['status'])}</td><td class='mono'>{_esc(r['vlan'])}</td><td class='mono'>{_esc(r['duplex_speed'])}</td>"
        f"<td>{'<span class=\"badge poe\">⚡' + _esc(r['poe_watts']) + 'W</span>' if r.get('poe_watts') else '-'}</td>"
        f"<td>{_esc(r['device_type_tag'] or '-')}</td><td>{_esc(r['neighbor_summary'])}</td></tr>"
        for r in data["port_rows"]
    ) or "<tr><td colspan='9'>No port records available</td></tr>"

    vlan_trs = "\n".join(
        f"<tr><td>{_esc(r['site_code'])}</td><td class='mono'><b>{_esc(r['vlan_id'])}</b></td><td>{_esc(r['name'])}</td>"
        f"<td class='mono'>{_esc(r['cidr'])}</td><td class='mono'>{_esc(r['gateway'])}</td><td>{_esc(r['status'])}</td><td>{_esc(r['remarks'])}</td></tr>"
        for r in data["vlan_rows"]
    ) or "<tr><td colspan='7'>No VLANs documented</td></tr>"

    ep_trs = "\n".join(
        f"<tr><td>{_esc(r['category'])}</td><td><b>{_esc(r['label'])}</b></td><td class='mono'>{_esc(r['mac'])}</td>"
        f"<td>{_esc(r['vendor'])}</td><td>{_esc(r['switch'])}</td><td class='mono'>{_esc(r['port'])}</td>"
        f"<td class='mono'>{_esc(r['vlan'])}</td><td>{'<span class=\"badge poe\">⚡' + _esc(r['poe_watts']) + 'W</span>' if r.get('poe_watts') else '-'}</td></tr>"
        for r in data["endpoint_rows"]
    ) or "<tr><td colspan='8'>No endpoints/APs recorded</td></tr>"

    fd_trs = "\n".join(
        f"<tr><td class='mono'><b>{_esc(f['id'])}</b></td><td>{_esc(f['scope'])}</td><td>{_esc(f['category'])}</td>"
        f"<td>{_esc(f['severity'])}</td><td>{_esc(f['observation'])}</td><td>{_esc(f['recommendation'])}</td></tr>"
        for f in data["findings"]
    )

    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="UTF-8"/>
<title>{_esc(meta['project_title'])} — {_esc(data['scope_label'])}</title>
<style>
  body {{ font-family: "Segoe UI", Arial, sans-serif; color: #0F172A; margin: 22px; background: #F8FAFC; }}
  .wrap {{ max-width: 1280px; margin: 0 auto; background: #FFF; padding: 28px; border: 1px solid #CBD5E1; border-radius: 8px; }}
  h1 {{ color: #{CRIMSON}; border-bottom: 2px solid #{NAVY}; padding-bottom: 6px; margin-top: 0; }}
  h2 {{ color: #{NAVY}; margin-top: 22px; }}
  table {{ width: 100%; border-collapse: collapse; font-size: 12px; margin-top: 8px; }}
  th {{ background: #{NAVY}; color: #FFF; padding: 6px 8px; text-align: left; border: 1px solid #{NAVY}; }}
  td {{ padding: 5px 8px; border: 1px solid #{BORDER_COLOR}; }}
  tr:nth-child(even) td {{ background: #{ZEBRA}; }}
  .mono {{ font-family: Consolas, monospace; font-size: 11px; }}
  .topo-box {{ border: 1px solid #CBD5E1; border-radius: 6px; padding: 8px; overflow-x: auto; background: #FFF; }}
  .topo-box svg {{ width: 100%; height: auto; display: block; }}
  .badge.poe {{ background: #{POE_BG}; color: #{POE_FG}; border: 1px solid #F59E0B; padding: 1px 6px; border-radius: 4px; font-weight: 700; font-size: 11px; }}
  .meta {{ color: #475569; font-size: 13px; margin-bottom: 16px; }}
</style></head><body><div class="wrap">
  <h1>{_esc(meta['organization'])} — {_esc(meta['project_title'])}</h1>
  <div class="meta"><b>Scope:</b> {_esc(data['scope_label'])} &nbsp;|&nbsp; <b>Author:</b> {_esc(meta['author'])} &nbsp;|&nbsp; <b>Version:</b> {_esc(meta['doc_version'])} &nbsp;|&nbsp; <b>Generated:</b> {_esc(now_str)} &nbsp;|&nbsp; <b>PoE Draw:</b> {f'{poe_total}W' if poe_total > 0 else '-'}</div>
  <h2>1. Device Information Inventory</h2>
  <table><thead><tr><th>Site</th><th>Role</th><th>Hostname</th><th>Mgmt IP</th><th>Model</th><th>S/N</th><th>OS</th><th>STP</th><th>Ports / PoE</th></tr></thead><tbody>{dev_trs}</tbody></table>
  <h2>2. 3D Isometric Network Topology</h2>
  <div class="topo-box">{data['topo_svg']}</div>
  <h2>3. Detailed Physical Port Allocation</h2>
  <table><thead><tr><th>Switch</th><th>Port</th><th>Description</th><th>Status</th><th>VLAN</th><th>Duplex/Speed</th><th>PoE</th><th>Type</th><th>Peer / MAC (OUI)</th></tr></thead><tbody>{port_trs}</tbody></table>
  <h2>4. VLAN &amp; IP Subnet (IPAM)</h2>
  <table><thead><tr><th>Site</th><th>VLAN</th><th>Name</th><th>CIDR</th><th>Gateway</th><th>Status</th><th>Remarks</th></tr></thead><tbody>{vlan_trs}</tbody></table>
  <h2>5. Connected Endpoints &amp; Access Points</h2>
  <table><thead><tr><th>Type</th><th>Label</th><th>MAC</th><th>Vendor</th><th>Switch</th><th>Port</th><th>VLAN</th><th>PoE</th></tr></thead><tbody>{ep_trs}</tbody></table>
  <h2>6. Technical Findings &amp; Recommendations</h2>
  <table><thead><tr><th>ID</th><th>Scope</th><th>Category</th><th>Severity</th><th>Observation</th><th>Recommendation</th></tr></thead><tbody>{fd_trs}</tbody></table>
</div></body></html>"""


# ---------------------------------------------------------------------------
# Report Storage & Public API
# ---------------------------------------------------------------------------
def _load_meta() -> list[dict[str, Any]]:
    ensure_dirs()
    if not META_FILE.is_file():
        return []
    try:
        d = json.loads(META_FILE.read_text(encoding="utf-8"))
        return d if isinstance(d, list) else []
    except Exception:
        return []


def _save_meta(items: list[dict[str, Any]]) -> None:
    ensure_dirs()
    tmp = META_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(META_FILE)


def list_reports() -> list[dict[str, Any]]:
    with _LOCK:
        items = _load_meta()
        valid = [it for it in items if (REPORTS_DIR / it.get("id", "")).is_dir()]
        valid.sort(key=lambda x: x.get("created_at", ""), reverse=True)
        return valid


def get_report_file(report_id: str, fmt: str) -> tuple[Path, str, str]:
    rid = (report_id or "").strip()
    ext = (fmt or "xlsx").strip().lower()
    if ext not in ("xlsx", "pdf", "html", "topo_pdf"):
        raise ValueError("Format must be xlsx, pdf, topo_pdf, or html.")
    with _LOCK:
        rec = next((i for i in _load_meta() if i.get("id") == rid), None)
    if not rec:
        raise FileNotFoundError(f"Report not found: {rid}")
    fname = rec.get("files", {}).get(ext)
    if not fname:
        raise FileNotFoundError(f"Format '{ext}' is not available for report {rid}.")
    target = (REPORTS_DIR / rid / fname).resolve()
    if not str(target).startswith(str(REPORTS_DIR.resolve())) or not target.is_file():
        raise FileNotFoundError(f"Report file missing: {fname}")
    ctype = {
        "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        "pdf": "application/pdf",
        "topo_pdf": "application/pdf",
        "html": "text/html; charset=utf-8",
    }[ext]
    return target, ctype, fname


def delete_report(report_id: str) -> list[dict[str, Any]]:
    rid = (report_id or "").strip()
    if not rid:
        raise ValueError("Report id is required.")
    with _LOCK:
        items = _load_meta()
        kept = [i for i in items if i.get("id") != rid]
        if len(kept) == len(items):
            raise ValueError(f"Report not found: {rid}")
        rdir = (REPORTS_DIR / rid).resolve()
        if str(rdir).startswith(str(REPORTS_DIR.resolve())) and rdir.is_dir():
            shutil.rmtree(rdir, ignore_errors=True)
        _save_meta(kept)
    return list_reports()


def generate_report(
    site_code: str = "",
    ips: list[str] | None = None,
    mode: str = "live",
    layout: str = "blueprint",
    organization: str = "",
    project_title: str = "",
    author: str = "",
    doc_version: str = "1.0",
    include_aps: bool = True,
    include_endpoints: bool = True,
    creds: dict[str, Any] | None = None,
    profile_id: str | None = None,
) -> dict[str, Any]:
    ensure_dirs()
    meta = {
        "organization": (organization or "Network Operations").strip(),
        "project_title": (project_title or "Network Infrastructure Technical Documentation").strip(),
        "author": (author or "Network Engineering Team").strip(),
        "doc_version": (doc_version or "1.0").strip(),
    }
    data = _collect_report_data(
        site_code=site_code,
        ips=ips,
        mode=mode,
        layout=layout,
        include_aps=include_aps,
        include_endpoints=include_endpoints,
        creds=creds,
        profile_id=profile_id,
    )

    rid = f"rep_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:5]}"
    rdir = REPORTS_DIR / rid
    rdir.mkdir(parents=True, exist_ok=True)
    base_name = f"Network_Report_{data['scope_slug']}"

    xlsx_name = f"{base_name}.xlsx"
    html_name = f"{base_name}.html"
    pdf_name = f"{base_name}.pdf"
    topo_pdf_name = f"Topology_{data['scope_slug']}.pdf"

    _build_excel_report(data, meta, rdir / xlsx_name)
    (rdir / html_name).write_text(_build_report_html(data, meta), encoding="utf-8")
    pdf_ok, pdf_err = _build_pdf_report(data, meta, rdir / pdf_name)

    topo_pdf_ok = False
    topo_pdf_err = ""
    try:
        t_bytes = export_topology_pdf_bytes(
            [
                {
                    "title": f"{data['scope_label']} — Network Topology",
                    "svg": data["topo_svg"],
                    "footer_left": f"{meta['organization']}  ·  {data['scope_label']}  ·  {data['node_count']} nodes, {data['link_count']} links",
                }
            ],
            organization=meta["organization"],
            doc_title=meta["project_title"],
        )
        (rdir / topo_pdf_name).write_bytes(t_bytes)
        topo_pdf_ok = True
    except Exception as e:
        topo_pdf_err = str(e)

    warnings = list(data["warnings"])
    if not pdf_ok:
        warnings.append(f"PDF export unavailable: {pdf_err}")
    if not topo_pdf_ok:
        warnings.append(f"Topology PDF unavailable: {topo_pdf_err}")

    files = {"xlsx": xlsx_name, "html": html_name}
    if pdf_ok:
        files["pdf"] = pdf_name
    if topo_pdf_ok:
        files["topo_pdf"] = topo_pdf_name

    rec = {
        "id": rid,
        "report_type": "full",
        "title": f"{meta['project_title']} — {data['scope_label']}",
        "scope_label": data["scope_label"],
        "site_code": data["site_code"],
        "mode": mode,
        "organization": meta["organization"],
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "device_count": len(data["devices"]),
        "port_count": len(data["port_rows"]),
        "vlan_count": len(data["vlan_rows"]),
        "endpoint_count": len(data["endpoint_rows"]),
        "finding_count": len(data["findings"]),
        "page_count": 1 if topo_pdf_ok else 0,
        "has_xlsx": True,
        "has_pdf": pdf_ok,
        "has_topo_pdf": topo_pdf_ok,
        "has_html": True,
        "files": files,
        "xlsx_url": f"/api/reports/download?id={rid}&fmt=xlsx",
        "pdf_url": f"/api/reports/download?id={rid}&fmt=pdf" if pdf_ok else "",
        "topo_pdf_url": f"/api/reports/download?id={rid}&fmt=topo_pdf" if topo_pdf_ok else "",
        "html_url": f"/api/reports/download?id={rid}&fmt=html",
        "warnings": warnings,
    }
    with _LOCK:
        items = _load_meta()
        items.insert(0, rec)
        _save_meta(items)
    return rec


def generate_topology_pdf_report(
    site_code: str = "",
    ips: list[str] | None = None,
    mode: str = "live",
    layout: str = "blueprint",
    organization: str = "",
    project_title: str = "",
    author: str = "",
    doc_version: str = "1.0",
    include_aps: bool = True,
    include_endpoints: bool = True,
    theme: str = "light",
    creds: dict[str, Any] | None = None,
    profile_id: str | None = None,
) -> dict[str, Any]:
    """Generate a standalone Landscape A3 Topology PDF (single device, single site, or All-Sites multi-page book)."""
    ensure_dirs()
    org = (organization or "Network Operations").strip()
    title = (project_title or "Network Topology Diagram").strip()
    sc = (site_code or "").strip().upper()
    selected_ips = [x.strip() for x in (ips or []) if x and x.strip()]

    ws = get_workspace_snapshot()
    pages: list[dict[str, Any]] = []
    warnings: list[str] = []
    total_nodes = 0
    total_links = 0
    dev_count = 0

    if not sc and not selected_ips:
        # Case A: All-Sites Multi-Page Topology Book (1 full landscape A3 page per site)
        sites_with_devs = [
            s
            for s in ws.get("sites", [])
            if any(d.get("site_code", "").upper() == s.get("code", "").upper() for d in ws.get("devices", []))
        ]
        if sites_with_devs:
            for s in sites_with_devs:
                s_code = s["code"]
                s_name = s.get("name") or s_code
                s_devs = [d for d in ws.get("devices", []) if d.get("site_code", "").upper() == s_code.upper()]
                try:
                    res = discover_topology(
                        site_code=s_code,
                        title=f"{s_name} ({s_code})",
                        mode=mode,
                        layout=layout,
                        theme=theme,
                        include_aps=include_aps,
                        include_endpoints=include_endpoints,
                        save=False,
                        creds=creds,
                        profile_id=profile_id,
                    )
                    pages.append(
                        {
                            "title": f"{s_name} ({s_code})",
                            "svg": res["svg"],
                            "footer_left": f"{org}  ·  {s_code} ({s_name})  ·  {res['node_count']} nodes, {res['link_count']} links",
                        }
                    )
                    total_nodes += res["node_count"]
                    total_links += res["link_count"]
                    dev_count += len(s_devs)
                    warnings.extend(res.get("warnings") or [])
                except Exception as e:
                    warnings.append(f"{s_code}: {e}")
        else:
            res = discover_topology(
                mode=mode,
                layout=layout,
                theme=theme,
                include_aps=include_aps,
                include_endpoints=include_endpoints,
                save=False,
                creds=creds,
                profile_id=profile_id,
            )
            pages.append(
                {
                    "title": title,
                    "svg": res["svg"],
                    "footer_left": f"{org}  ·  All Devices  ·  {res['node_count']} nodes, {res['link_count']} links",
                }
            )
            total_nodes = res["node_count"]
            total_links = res["link_count"]
            dev_count = len(ws.get("devices", []))
            warnings.extend(res.get("warnings") or [])
        scope_label = f"All Sites ({len(pages)} pages)"
        scope_slug = "All_Sites"
    else:
        # Case B: Single Site or Single Device / IPs
        res = discover_topology(
            ips=selected_ips or None,
            site_code=sc,
            mode=mode,
            layout=layout,
            theme=theme,
            include_aps=include_aps,
            include_endpoints=include_endpoints,
            save=False,
            creds=creds,
            profile_id=profile_id,
        )
        if selected_ips and len(selected_ips) == 1:
            dev = next((d for d in ws.get("devices", []) if d.get("ip") == selected_ips[0]), None)
            hn = (dev or {}).get("hostname") or selected_ips[0]
            scope_label = f"{hn} ({selected_ips[0]})"
            scope_slug = re.sub(r"[^A-Za-z0-9_-]+", "_", hn).strip("_") or "Device"
            dev_count = 1
        elif sc:
            smeta = get_site_meta(sc)
            scope_label = f"{smeta.get('name', sc)} ({sc})"
            scope_slug = re.sub(r"[^A-Za-z0-9_-]+", "_", f"{sc}_{smeta.get('name', '')}").strip("_") or sc
            dev_count = sum(1 for d in ws.get("devices", []) if d.get("site_code", "").upper() == sc)
        else:
            scope_label = f"{len(selected_ips)} Device(s)"
            scope_slug = "Selected_Devices"
            dev_count = len(selected_ips)
        pages.append(
            {
                "title": res["title"],
                "svg": res["svg"],
                "footer_left": f"{org}  ·  {scope_label}  ·  {res['node_count']} nodes, {res['link_count']} links",
            }
        )
        total_nodes = res["node_count"]
        total_links = res["link_count"]
        warnings.extend(res.get("warnings") or [])

    if not pages:
        raise ValueError("No topology pages could be generated for the selected scope.")

    pdf_bytes = export_topology_pdf_bytes(pages, organization=org, doc_title=title)
    rid = f"topo_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:5]}"
    rdir = REPORTS_DIR / rid
    rdir.mkdir(parents=True, exist_ok=True)
    pdf_name = f"Network_Topology_{scope_slug}.pdf"
    (rdir / pdf_name).write_bytes(pdf_bytes)

    rec = {
        "id": rid,
        "report_type": "topology",
        "title": f"{title} — {scope_label}",
        "scope_label": scope_label,
        "site_code": sc,
        "mode": mode,
        "organization": org,
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "device_count": dev_count,
        "port_count": total_links,
        "vlan_count": 0,
        "endpoint_count": total_nodes,
        "finding_count": 0,
        "page_count": len(pages),
        "has_xlsx": False,
        "has_pdf": True,
        "has_topo_pdf": True,
        "has_html": False,
        "files": {"pdf": pdf_name, "topo_pdf": pdf_name},
        "xlsx_url": "",
        "pdf_url": f"/api/reports/download?id={rid}&fmt=pdf",
        "topo_pdf_url": f"/api/reports/download?id={rid}&fmt=topo_pdf",
        "html_url": "",
        "warnings": warnings,
    }
    with _LOCK:
        items = _load_meta()
        items.insert(0, rec)
        _save_meta(items)
    return rec
