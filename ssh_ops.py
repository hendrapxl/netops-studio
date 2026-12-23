"""Read-only multi-vendor SSH operations, parsers, config diffing, backups, and live topology discovery."""

from __future__ import annotations

import concurrent.futures
import difflib
import re
import socket
import time
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any

from netmiko import ConnectHandler

from storage import (
    BACKUPS_DIR,
    ensure_dirs,
    find_latest_audit_status,
    get_device_by_ip,
    get_device_type,
    get_site_meta,
    get_workspace_snapshot,
    list_baselines_for_ip,
    lookup_oui,
    read_baseline_config,
    resolve_device_creds,
)
from topology_engine import render_topology_svg, save_generated_topology

FORBIDDEN_TOKENS = (
    "\n",
    "\r",
    ";",
    "&&",
    "||",
    "| redirect",
    "| tee",
    "| append",
)
FORBIDDEN_KEYWORDS = re.compile(
    r"\b(conf(?:ig(?:ure)?)?|write|wr\b|reload|reboot|erase|delete|format|copy|mkdir|rmdir|rename|debug|undebug|shut(?:down)?|no\s+shut|clear|reset|commit|rollback|set\s+|add\s+|remove\s+|edit\s+|execute\s+|disable\b|enable\s+)\b",
    re.I,
)

MIKROTIK_PRINT_RE = re.compile(
    r"^/(?:system|interface|ip|ipv6|routing|tool|log|snmp|user|bridge|vlan|queue|radius)\b.*\bprint\b",
    re.I,
)
MIKROTIK_EXPORT_RE = re.compile(
    r"^/export(?:\s+(?:terse|compact|verbose|show-sensitive=no))*$",
    re.I,
)

ENABLE_DRIVERS = {
    "cisco_ios",
    "cisco_nxos",
    "cisco_asa",
    "cisco_s300",
    "hp_procurve",
    "aruba_osswitch",
    "arista_eos",
    "ruijie_os",
}

BACKUP_CMD_MAP: dict[str, str] = {
    "cisco_ios": "show running-config",
    "cisco_nxos": "show running-config",
    "cisco_xr": "show running-config",
    "cisco_asa": "show running-config",
    "cisco_ftd": "show running-config",
    "cisco_s300": "show running-config",
    "mikrotik_routeros": "/export terse",
    "mikrotik_switchos": "show running-config",
    "aruba_aoscx": "show running-config",
    "aruba_os": "show running-config",
    "aruba_osswitch": "show running-config",
    "hp_procurve": "show running-config",
    "hp_comware": "display current-configuration",
    "fortinet": "show full-configuration",
    "paloalto_panos": "show config running",
    "checkpoint_gaia": "show configuration",
    "sophos_sfos": "show network interfaces",
    "juniper_junos": "show configuration | display set",
    "huawei": "display current-configuration",
    "arista_eos": "show running-config",
    "ubiquiti_edgerouter": "show configuration commands",
    "ubiquiti_edgeswitch": "show running-config",
    "ubiquiti_unifiswitch": "show running-config",
    "ruijie_os": "show running-config",
    "dell_os10": "show running-configuration",
    "dell_force10": "show running-config",
    "extreme_exos": "show configuration",
    "f5_tmsh": "show running-config",
    "vyos": "show configuration commands",
    "linux": "uname -a && ip -br addr",
}


def enforce_show_only(command: str) -> str:
    cmd = (command or "").strip()
    if not cmd:
        raise ValueError("Command cannot be empty.")
    low = cmd.lower()
    for tok in FORBIDDEN_TOKENS:
        if tok in low:
            raise ValueError(f"Read-only guard: forbidden token ({tok!r}).")
    allowed = (
        low.startswith("show ")
        or low.startswith("sh ")
        or low.startswith("display ")
        or low.startswith("get ")
        or low.startswith("diagnose sys")
        or low.startswith("diagnose hardware")
        or low.startswith("diagnose netlink")
        or bool(MIKROTIK_EXPORT_RE.match(cmd))
        or bool(MIKROTIK_PRINT_RE.match(cmd))
    )
    if not allowed:
        raise ValueError(
            f"Read-only guard: only read-only show/display/get/print/export commands are allowed (blocked: {cmd!r})."
        )
    if FORBIDDEN_KEYWORDS.search(cmd):
        raise ValueError(
            f"Read-only guard: mutating keyword detected in command: {cmd!r}."
        )
    return cmd


def validate_port_name(port: str) -> str:
    p = (port or "").strip()
    if not re.match(
        r"^(?:Gi|GigabitEthernet|Te|TenGigabitEthernet|Fa|FastEthernet|Po|Port-channel|Twe|TwentyFiveGigabitEthernet|Eth|Ethernet|ether|sfp|ge-|xe-|1/1/)[\d/.\-]+$",
        p,
        re.I,
    ):
        raise ValueError(f"Invalid port name: {port!r}")
    return p


def short_intf(intf: str) -> str:
    intf = re.sub(r"\s+", "", intf or "")
    intf = re.sub(r"^TwentyFiveGigabitEthernet", "Twe", intf)
    intf = re.sub(r"^TenGigabitEthernet", "Te", intf)
    intf = re.sub(r"^GigabitEthernet", "Gi", intf)
    intf = re.sub(r"^FastEthernet", "Fa", intf)
    intf = re.sub(r"^Port-channel", "Po", intf)
    return intf


def full_intf(intf: str) -> str:
    p = short_intf(intf)
    if p.startswith("Gi"):
        return "GigabitEthernet" + p[2:]
    if p.startswith("Te"):
        return "TenGigabitEthernet" + p[2:]
    if p.startswith("Fa"):
        return "FastEthernet" + p[2:]
    if p.startswith("Po"):
        return "Port-channel" + p[2:]
    return intf


def tcp_check(ip: str, port: int = 22, timeout: float = 4.0) -> None:
    s = socket.socket()
    s.settimeout(timeout)
    try:
        s.connect((ip, port))
    finally:
        s.close()


def connect_device(
    ip: str,
    creds: dict[str, Any] | None = None,
    profile_id: str | None = None,
    device_type: str | None = None,
):
    user, pw, sec, port = resolve_device_creds(ip, override_creds=creds, profile_id=profile_id)
    dtype = get_device_type(ip, override_type=device_type)
    tcp_check(ip, port, timeout=4.0)
    kwargs: dict[str, Any] = {
        "device_type": dtype,
        "ip": ip,
        "username": user,
        "password": pw,
        "port": port,
        "conn_timeout": 8,
        "auth_timeout": 15,
        "banner_timeout": 15,
    }
    if dtype in ENABLE_DRIVERS or dtype == "aruba_aoscx":
        kwargs["secret"] = sec
    conn = ConnectHandler(**kwargs)
    if dtype in ENABLE_DRIVERS:
        try:
            conn.enable()
        except Exception:
            pass
    return conn, dtype


def _safe_send(conn, cmd: str, timeout: int = 35) -> str:
    try:
        return conn.send_command(cmd, read_timeout=timeout)
    except Exception as e:
        return f"(command failed: {e})"


# ---------------------------------------------------------------------------
# CLI Parsers (Cisco/Aruba/MikroTik/Multi-vendor)
# ---------------------------------------------------------------------------
def parse_status(txt: str) -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []
    for line in (txt or "").splitlines():
        m = re.match(
            r"^((?:Gi|Te|Fa|Po|Twe|Eth)\S+)\s+(.*?)\s+(connected|notconnect|disabled|err-disabled)\s+(\S+)\s+(\S+)\s+(\S+)\s*(.*)$",
            line,
        )
        if m:
            rows.append(
                {
                    "port": m.group(1),
                    "name": m.group(2).strip(),
                    "status": m.group(3),
                    "vlan": m.group(4),
                    "duplex": m.group(5),
                    "speed": m.group(6),
                    "media": m.group(7).strip(),
                }
            )
    return rows


def parse_mikrotik_interfaces(txt: str) -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []
    for line in (txt or "").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or line.startswith("Flags:"):
            continue
        m_name = re.search(r"name=(\S+)", line)
        if not m_name:
            continue
        flags_m = re.match(r"^\d+\s+([A-Z]+)\s+", line)
        flags = flags_m.group(1) if flags_m else ""
        if "X" in flags:
            status = "disabled"
        elif "R" in flags:
            status = "connected"
        else:
            status = "notconnect"
        m_type = re.search(r"type=(\S+)", line)
        m_comment = re.search(r"comment=\"([^\"]*)\"", line)
        rows.append(
            {
                "port": m_name.group(1),
                "name": m_comment.group(1) if m_comment else (m_type.group(1) if m_type else ""),
                "status": status,
                "vlan": "-",
                "duplex": "-",
                "speed": "-",
                "media": m_type.group(1) if m_type else "",
            }
        )
    return rows


def parse_mikrotik_neighbors(txt: str) -> dict[str, dict[str, str]]:
    out: dict[str, dict[str, str]] = {}
    for blk in re.split(r"\n\s*\d+\s+", "\n" + (txt or "")):
        im = re.search(r"interface=([^\s]+)", blk)
        idm = re.search(r"identity=\"?([^\"\n]+?)\"?(?:\s+\w+=|\n|$)", blk)
        adm = re.search(r"address=(\d+\.\d+\.\d+\.\d+)", blk)
        plm = re.search(r"platform=\"?([^\"\n]+?)\"?(?:\s+\w+=|\n|$)", blk)
        inm = re.search(r"interface-name=\"?([^\"\n]+?)\"?(?:\s+\w+=|\n|$)", blk)
        if im and idm:
            lport = im.group(1).split(",")[0].strip()
            out[lport] = {
                "protocol": "MNDP/LLDP",
                "name": idm.group(1).strip(),
                "remote_port": inm.group(1).strip() if inm else "",
                "platform": plm.group(1).strip() if plm else "MikroTik",
                "ip": adm.group(1) if adm else "",
            }
    return out


def parse_poe(txt: str) -> dict[str, dict[str, str]]:
    out: dict[str, dict[str, str]] = {}
    for line in (txt or "").splitlines():
        m = re.match(
            r"^((?:Gi|Fa)\S+)\s+(\S+)\s+(on|off|faulty)\s+([\d.]+)\s+(.+?)\s+(\S+)\s+([\d.]+)\s*$",
            line,
        )
        if m:
            out[m.group(1)] = {
                "admin": m.group(2),
                "oper": m.group(3),
                "watts": m.group(4),
                "device": m.group(5).strip(),
                "class": m.group(6).strip(),
                "max_watts": m.group(7),
            }
    return out


def parse_cdp(txt: str) -> dict[str, dict[str, str]]:
    out: dict[str, dict[str, str]] = {}
    for blk in (txt or "").split("-------------------------"):
        dev = re.search(r"Device ID:\s*(.+)", blk)
        intf = re.search(
            r"Interface:\s*([^,]+),\s*Port ID \(outgoing port\):\s*(.+)", blk
        )
        plat = re.search(r"Platform:\s*([^,]+)", blk)
        ipm = re.search(r"IP address:\s*(\d+\.\d+\.\d+\.\d+)", blk)
        if dev and intf:
            out[short_intf(intf.group(1).strip())] = {
                "protocol": "CDP",
                "name": dev.group(1).strip(),
                "remote_port": intf.group(2).strip(),
                "platform": plat.group(1).strip() if plat else "",
                "ip": ipm.group(1) if ipm else "",
            }
    return out


def parse_lldp(txt: str) -> dict[str, dict[str, str]]:
    out: dict[str, dict[str, str]] = {}
    for blk in (txt or "").split("------------------------------------------------"):
        li = re.search(r"Local Intf:\s*(\S+)", blk)
        if not li:
            continue
        sn = re.search(r"System Name:\s*(.+)", blk)
        pi = re.search(r"Port id:\s*(.+)", blk)
        sd = re.search(r"System Description:\s*\n(.+)", blk)
        ipm = re.search(r"IP:\s*(\d+\.\d+\.\d+\.\d+)", blk)
        name = sn.group(1).strip() if sn else ""
        if "not advertised" in name.lower():
            name = ""
        port_id = pi.group(1).strip() if pi else ""
        if "not advertised" in port_id.lower():
            port_id = ""
        desc = sd.group(1).strip() if sd else ""
        if "not advertised" in desc.lower():
            desc = ""
        out[short_intf(li.group(1).strip())] = {
            "protocol": "LLDP",
            "name": name,
            "remote_port": port_id,
            "description": desc,
            "ip": ipm.group(1) if ipm else "",
        }
    return out


def parse_mac_table(txt: str) -> dict[str, list[dict[str, str]]]:
    by_port: dict[str, list[dict[str, str]]] = {}
    for line in (txt or "").splitlines():
        m = re.match(
            r"^\s*(\d+)\s+([0-9a-fA-F]{4}\.[0-9a-fA-F]{4}\.[0-9a-fA-F]{4})\s+(\S+)\s+(\S+)",
            line,
        )
        if m:
            port = short_intf(m.group(4))
            mac = m.group(2).lower()
            by_port.setdefault(port, []).append(
                {
                    "vlan": m.group(1),
                    "mac": mac,
                    "type": m.group(3),
                    "vendor": lookup_oui(mac),
                }
            )
    return by_port


def parse_hostname(run_cfg: str) -> str:
    m = re.search(r"^hostname\s+(\S+)", run_cfg or "", re.M)
    if m:
        return m.group(1).strip().strip('"')
    m2 = re.search(r"^sysname\s+(\S+)", run_cfg or "", re.M)
    if m2:
        return m2.group(1).strip()
    m3 = re.search(r"name:\s*(\S+)", run_cfg or "", re.I)
    if m3:
        return m3.group(1).strip()
    m4 = re.search(r"set system host-name\s+(\S+)", run_cfg or "")
    return m4.group(1).strip().strip('"') if m4 else "UNKNOWN"


def normalize_cfg_for_diff(cfg: str, strip_secrets: bool = False) -> list[str]:
    lines = [l.rstrip() for l in (cfg or "").splitlines()]
    for i, l in enumerate(lines):
        if l.startswith("version "):
            lines = lines[i:]
            break
    out: list[str] = []
    in_cert_block = False
    for l in lines:
        if l.startswith("! Last configuration change") or l.startswith("! NVRAM config last updated"):
            continue
        if l.startswith("! Fallback backup") or l.startswith("! Source:"):
            continue
        if re.match(r"^\s*certificate self-signed\s+\S+\s*$", l):
            out.append(" certificate self-signed 01 <normalized>")
            in_cert_block = True
            continue
        if re.match(r"^\s*certificate self-signed\s+\S+\s+nvram:", l):
            out.append(" certificate self-signed 01 <normalized>")
            continue
        if in_cert_block:
            if l.strip() == "quit":
                out.append("  quit")
                in_cert_block = False
            continue
        if strip_secrets:
            l = re.sub(r"^(enable password \d+ ).+$", r"\1<removed>", l)
            l = re.sub(r"^(enable secret \d+ ).+$", r"\1<removed>", l)
            l = re.sub(r"^(username \S+ privilege \d+ secret \d+ ).+$", r"\1<removed>", l)
            l = re.sub(r"^(username \S+ secret \d+ ).+$", r"\1<removed>", l)
            l = re.sub(r"^(snmp-server community )\S+( .+)$", r"\1<removed>\2", l)
        out.append(l)
    return out


# ---------------------------------------------------------------------------
# Public Operations
# ---------------------------------------------------------------------------
def inspect_switch(
    ip: str,
    creds: dict[str, Any] | None = None,
    profile_id: str | None = None,
) -> dict[str, Any]:
    t0 = time.time()
    conn, dtype = connect_device(ip, creds=creds, profile_id=profile_id)
    try:
        if dtype == "mikrotik_routeros":
            cmds = {
                "clock": "/system clock print",
                "version": "/system resource print",
                "hostname": "/system identity print",
                "status": "/interface print terse",
                "vlan": "/interface vlan print",
                "trunk": "/interface bridge vlan print",
                "poe": "",
                "cdp": "/ip neighbor print detail",
                "lldp": "",
                "mac": "",
            }
        elif dtype == "fortinet":
            cmds = {
                "clock": "execute date",
                "version": "get system status",
                "hostname": "get system status",
                "status": "get system interface physical",
                "vlan": "get system interface",
                "trunk": "get system arp",
                "poe": "",
                "cdp": "",
                "lldp": "diagnose lldp neighbor summary",
                "mac": "",
            }
        elif dtype == "juniper_junos":
            cmds = {
                "clock": "show system uptime",
                "version": "show version",
                "hostname": "show configuration system host-name",
                "status": "show interfaces terse",
                "vlan": "show vlans",
                "trunk": "show interfaces descriptions",
                "poe": "show poe interface",
                "cdp": "",
                "lldp": "show lldp neighbors",
                "mac": "show ethernet-switching table",
            }
        elif dtype == "huawei":
            cmds = {
                "clock": "display clock",
                "version": "display version",
                "hostname": "display current-configuration | include sysname",
                "status": "display interface brief",
                "vlan": "display vlan",
                "trunk": "display port vlan",
                "poe": "display poe power-state",
                "cdp": "",
                "lldp": "display lldp neighbor brief",
                "mac": "display mac-address",
            }
        elif dtype == "aruba_aoscx":
            cmds = {
                "clock": "show clock",
                "version": "show version",
                "hostname": "show hostname",
                "status": "show interface brief",
                "trunk": "show vlan",
                "vlan": "show vlan",
                "poe": "show power-over-ethernet brief",
                "cdp": "show cdp neighbor-info detail",
                "lldp": "show lldp neighbor-info detail",
                "mac": "show mac-address-table",
            }
        else:
            cmds = {
                "clock": "show clock",
                "version": "show version | include uptime|restarted|Model number|System serial",
                "hostname": "show running-config | include ^hostname",
                "status": "show interfaces status",
                "trunk": "show interfaces trunk",
                "vlan": "show vlan brief",
                "poe": "show power inline",
                "cdp": "show cdp neighbors detail",
                "lldp": "show lldp neighbors detail",
                "mac": "show mac address-table dynamic",
            }
        raw = {k: (_safe_send(conn, v, 35) if v else "") for k, v in cmds.items()}
    finally:
        conn.disconnect()

    dev = get_device_by_ip(ip) or {}
    if dtype == "aruba_aoscx":
        hn = raw["hostname"].strip()
    elif dtype == "mikrotik_routeros":
        m = re.search(r"name:\s*(\S+)", raw["hostname"])
        hn = m.group(1) if m else dev.get("hostname", ip)
    else:
        hn = parse_hostname(raw["hostname"])
    if not hn or hn == "UNKNOWN":
        hn = dev.get("hostname", ip)

    if dtype == "mikrotik_routeros":
        st_rows = parse_mikrotik_interfaces(raw["status"])
        cdp_map = parse_mikrotik_neighbors(raw["cdp"])
        lldp_map = {}
        poe_map = {}
        mac_map = {}
    else:
        st_rows = parse_status(raw["status"])
        poe_map = parse_poe(raw["poe"])
        cdp_map = parse_cdp(raw["cdp"])
        lldp_map = parse_lldp(raw["lldp"])
        mac_map = parse_mac_table(raw["mac"])

    ports: list[dict[str, Any]] = []
    connected_cnt = 0
    poe_on_cnt = 0
    poe_total_w = 0.0
    for row in st_rows:
        p = row["port"]
        if row["status"] == "connected":
            connected_cnt += 1
        po = poe_map.get(p)
        if po and po["oper"] == "on":
            poe_on_cnt += 1
            try:
                poe_total_w += float(po["watts"])
            except ValueError:
                pass
        cd = cdp_map.get(p)
        ll = lldp_map.get(p)
        macs = mac_map.get(p, [])
        neighbor = ""
        if cd:
            neighbor = f"{cd.get('protocol', 'CDP')}: {cd['name'].split('.')[0]} [{short_intf(cd['remote_port'])}]"
        elif ll and ll["name"]:
            neighbor = f"LLDP: {ll['name'].split('.')[0]} [{short_intf(ll['remote_port'])}]"
        elif macs and len(macs) <= 2:
            v = macs[0]["vendor"]
            neighbor = f"MAC: {macs[0]['mac']}" + (f" ({v[:28]})" if v else "")
        elif macs:
            neighbor = f"{len(macs)} MACs"

        ports.append(
            {
                **row,
                "poe": po,
                "cdp": cd,
                "lldp": ll,
                "mac_count": len(macs),
                "macs": macs[:10],
                "neighbor_summary": neighbor,
            }
        )

    return {
        "ip": ip,
        "hostname": hn,
        "device_type": dtype,
        "clock": raw["clock"].strip(),
        "version_summary": raw["version"].strip()[:1200],
        "summary": {
            "total_ports": len(ports),
            "connected_ports": connected_cnt,
            "poe_active_ports": poe_on_cnt,
            "poe_total_watts": round(poe_total_w, 1),
        },
        "ports": ports,
        "raw": {
            "trunk": raw["trunk"],
            "vlan": raw["vlan"],
            "status": raw["status"],
        },
        "elapsed_sec": round(time.time() - t0, 2),
    }


def inspect_port(
    ip: str,
    port: str,
    creds: dict[str, Any] | None = None,
    profile_id: str | None = None,
) -> dict[str, Any]:
    t0 = time.time()
    p_valid = validate_port_name(port)
    p_full = full_intf(p_valid)
    p_short = short_intf(p_valid)
    m_tok = re.search(r"(\d+/\d+(?:/\d+)?)$", p_short)
    log_tok = m_tok.group(1) if m_tok else p_short

    conn, _dtype = connect_device(ip, creds=creds, profile_id=profile_id)
    try:
        raw = {
            "clock": _safe_send(conn, "show clock", 20),
            "run_intf": _safe_send(conn, f"show running-config interface {p_full}", 25),
            "intf_detail": _safe_send(conn, f"show interfaces {p_full}", 25),
            "poe": _safe_send(conn, f"show power inline {p_full}", 20),
            "mac": _safe_send(conn, f"show mac address-table interface {p_full}", 20),
            "cdp": _safe_send(conn, f"show cdp neighbors {p_full} detail", 20),
            "lldp": _safe_send(conn, f"show lldp neighbors {p_full} detail", 20),
            "log": _safe_send(conn, f"show logging | include {log_tok}|CONFIG_I", 25),
        }
    finally:
        conn.disconnect()

    macs = parse_mac_table(raw["mac"]).get(p_short, [])
    if not macs:
        for lst in parse_mac_table(raw["mac"]).values():
            macs.extend(lst)

    poe_info = parse_poe(raw["poe"]).get(p_short)
    cdp_info = list(parse_cdp(raw["cdp"]).values())
    lldp_info = list(parse_lldp(raw["lldp"]).values())

    line_status = ""
    speed_duplex = ""
    in_rate = ""
    out_rate = ""
    in_err = ""
    for line in raw["intf_detail"].splitlines():
        if "line protocol is" in line and not line_status:
            line_status = line.strip()
        elif "media type is" in line:
            speed_duplex = line.strip()
        elif "5 minute input rate" in line:
            in_rate = line.strip()
        elif "5 minute output rate" in line:
            out_rate = line.strip()
        elif "input errors" in line:
            in_err = line.strip()

    return {
        "ip": ip,
        "port": p_short,
        "port_full": p_full,
        "clock": raw["clock"].strip(),
        "parsed": {
            "line_status": line_status,
            "speed_duplex": speed_duplex,
            "in_rate": in_rate,
            "out_rate": out_rate,
            "in_errors": in_err,
            "poe": poe_info,
            "macs": macs,
            "cdp": cdp_info,
            "lldp": lldp_info,
        },
        "raw": raw,
        "elapsed_sec": round(time.time() - t0, 2),
    }


def check_changes(
    ip: str,
    baseline_id: str | None = None,
    creds: dict[str, Any] | None = None,
    profile_id: str | None = None,
) -> dict[str, Any]:
    t0 = time.time()
    conn, dtype = connect_device(ip, creds=creds, profile_id=profile_id)
    try:
        cfg_cmd = BACKUP_CMD_MAP.get(dtype, "show running-config")
        clock = _safe_send(conn, "/system clock print" if dtype == "mikrotik_routeros" else "show clock", 20).strip()
        ver = _safe_send(conn, "/system resource print" if dtype == "mikrotik_routeros" else "show version | include uptime|restarted", 20).strip()
        run_cfg = _safe_send(conn, cfg_cmd, 45)
        start_cfg = "" if dtype == "mikrotik_routeros" else _safe_send(conn, "show startup-config", 45)
        status_now = "" if dtype == "mikrotik_routeros" else _safe_send(conn, "show interfaces status", 30)
    finally:
        conn.disconnect()

    hn = parse_hostname(run_cfg) or (get_device_by_ip(ip) or {}).get("hostname", ip)
    last_change_run = (
        re.findall(r"^! Last configuration change.+$", run_cfg, re.M) or ["-"]
    )[0]
    last_change_start = (
        re.findall(r"^! NVRAM config last updated.+$", start_cfg, re.M) or ["-"]
    )[0]

    sr_diff = (
        list(
            difflib.unified_diff(
                normalize_cfg_for_diff(start_cfg, strip_secrets=False),
                normalize_cfg_for_diff(run_cfg, strip_secrets=False),
                fromfile="startup-config (NVRAM)",
                tofile="running-config (LIVE)",
                lineterm="",
            )
        )
        if start_cfg
        else []
    )

    baselines = list_baselines_for_ip(ip)
    chosen_baseline = baseline_id or (baselines[0]["id"] if baselines else None)
    base_label = "(no baseline found)"
    br_diff: list[str] = []
    if chosen_baseline:
        base_label, base_cfg = read_baseline_config(chosen_baseline)
        strip_sec = "<removed>" in base_cfg
        br_diff = list(
            difflib.unified_diff(
                normalize_cfg_for_diff(base_cfg, strip_secrets=strip_sec),
                normalize_cfg_for_diff(run_cfg, strip_secrets=strip_sec),
                fromfile=base_label,
                tofile="running-config (LIVE)",
                lineterm="",
            )
        )

    audit_label, audit_status_txt = find_latest_audit_status(ip)
    port_diffs: list[dict[str, str]] = []
    if audit_status_txt and status_now:
        old_map = {r["port"]: r for r in parse_status(audit_status_txt)}
        new_map = {r["port"]: r for r in parse_status(status_now)}
        for p, nr in new_map.items():
            orow = old_map.get(p)
            if not orow:
                continue
            changes: list[str] = []
            if orow["status"] != nr["status"]:
                changes.append(f"status: {orow['status']} -> {nr['status']}")
            if orow["vlan"] != nr["vlan"]:
                changes.append(f"vlan: {orow['vlan']} -> {nr['vlan']}")
            if orow["speed"] != nr["speed"]:
                changes.append(f"speed: {orow['speed']} -> {nr['speed']}")
            if changes:
                port_diffs.append(
                    {
                        "port": p,
                        "name": nr["name"],
                        "old_status": orow["status"],
                        "new_status": nr["status"],
                        "old_vlan": orow["vlan"],
                        "new_vlan": nr["vlan"],
                        "old_speed": orow["speed"],
                        "new_speed": nr["speed"],
                        "summary": "; ".join(changes),
                    }
                )

    return {
        "ip": ip,
        "hostname": hn,
        "clock": clock,
        "version_summary": ver,
        "last_change_run": last_change_run,
        "last_change_start": last_change_start,
        "startup_vs_running": {
            "has_changes": bool(sr_diff),
            "diff": "\n".join(sr_diff),
        },
        "baseline_vs_running": {
            "baseline_id": chosen_baseline,
            "baseline_label": base_label,
            "available_baselines": [
                {"id": b["id"], "label": b["label"]} for b in baselines
            ],
            "has_changes": bool(br_diff),
            "diff": "\n".join(br_diff),
        },
        "port_status_diff": {
            "source_label": audit_label,
            "has_changes": bool(port_diffs),
            "changes": port_diffs,
        },
        "elapsed_sec": round(time.time() - t0, 2),
    }


def _backup_one(
    ip: str,
    batch_dir: Path,
    include_audit: bool,
    creds: dict[str, Any] | None,
    profile_id: str | None,
) -> dict[str, Any]:
    t0 = time.time()
    sw = get_device_by_ip(ip)
    site_code = sw["site_code"] if sw else "OTHER"
    smeta = get_site_meta(site_code)
    folder_name = smeta.get("folder") or "Other"
    fallback_hn = sw["hostname"] if sw else ip
    rec: dict[str, Any] = {
        "ip": ip,
        "site_code": site_code,
        "site": smeta.get("name", site_code),
        "hostname": fallback_hn,
        "ok": False,
        "error": "",
        "file": "",
        "size": 0,
        "audit_file": "",
    }
    try:
        conn, dtype = connect_device(ip, creds=creds, profile_id=profile_id)
        try:
            cfg_cmd = BACKUP_CMD_MAP.get(dtype, "show running-config")
            run_cfg = conn.send_command(cfg_cmd, read_timeout=60).strip()
            hn = parse_hostname(run_cfg)
            if hn == "UNKNOWN":
                hn = fallback_hn
            safe_hn = re.sub(r'[\\/*?:"<>|\s]+', "_", hn)
            site_dir = batch_dir / folder_name
            site_dir.mkdir(parents=True, exist_ok=True)
            cfg_path = site_dir / f"{ip}_{safe_hn}_running-config.txt"
            cfg_path.write_text(run_cfg.replace("\r\n", "\n") + "\n", encoding="utf-8")
            rec["hostname"] = hn
            rec["file"] = str(cfg_path.relative_to(BACKUPS_DIR)).replace("\\", "/")
            rec["size"] = cfg_path.stat().st_size

            if include_audit and dtype == "cisco_ios":
                aud_cmds = [
                    "show version",
                    "show inventory",
                    "show interfaces status",
                    "show interfaces trunk",
                    "show vlan brief",
                    "show cdp neighbors detail",
                    "show lldp neighbors detail",
                    "show power inline",
                    "show mac address-table dynamic",
                ]
                parts = []
                for c in aud_cmds:
                    out = _safe_send(conn, c, 45)
                    parts.append(f"{'='*80}\nCOMMAND: {c}\n{'='*80}\n{out}\n")
                aud_path = site_dir / f"{ip}_{safe_hn}_audit.txt"
                aud_path.write_text("\n".join(parts), encoding="utf-8")
                rec["audit_file"] = str(aud_path.relative_to(BACKUPS_DIR)).replace("\\", "/")
            rec["ok"] = True
        finally:
            conn.disconnect()
    except Exception as e:
        rec["error"] = str(e)
    rec["elapsed_sec"] = round(time.time() - t0, 2)
    return rec


def backup_switches(
    ips: list[str],
    include_audit: bool = False,
    creds: dict[str, Any] | None = None,
    profile_id: str | None = None,
) -> dict[str, Any]:
    ensure_dirs()
    clean_ips = [ip.strip() for ip in ips if ip and ip.strip()]
    if not clean_ips:
        raise ValueError("Select or enter at least 1 device IP to back up.")
    batch_id = datetime.now().strftime("%Y%m%d_%H%M%S")
    batch_dir = BACKUPS_DIR / batch_id
    batch_dir.mkdir(parents=True, exist_ok=True)

    results: list[dict[str, Any]] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=10) as ex:
        futs = [
            ex.submit(_backup_one, ip, batch_dir, include_audit, creds, profile_id)
            for ip in clean_ips
        ]
        for fut in futs:
            results.append(fut.result())

    zip_path = batch_dir / f"backup_{batch_id}.zip"
    ok_files = 0
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for f in sorted(batch_dir.rglob("*.txt")):
            zf.write(f, arcname=str(f.relative_to(batch_dir)).replace("\\", "/"))
            ok_files += 1

    ok_cnt = sum(1 for r in results if r["ok"])
    return {
        "batch_id": batch_id,
        "total": len(results),
        "success": ok_cnt,
        "failed": len(results) - ok_cnt,
        "files_in_zip": ok_files,
        "zip_url": f"/api/backups/zip?batch={batch_id}",
        "results": results,
    }


def list_backup_batches() -> list[dict[str, Any]]:
    ensure_dirs()
    batches: list[dict[str, Any]] = []
    if not BACKUPS_DIR.is_dir():
        return batches
    for bdir in sorted(BACKUPS_DIR.iterdir(), reverse=True):
        if not bdir.is_dir():
            continue
        files = []
        for f in sorted(bdir.rglob("*.txt")):
            rel = str(f.relative_to(BACKUPS_DIR)).replace("\\", "/")
            files.append(
                {
                    "name": f.name,
                    "relpath": rel,
                    "site": f.parent.name,
                    "size": f.stat().st_size,
                }
            )
        if not files:
            continue
        has_zip = (bdir / f"backup_{bdir.name}.zip").is_file()
        batches.append(
            {
                "batch_id": bdir.name,
                "source": "app",
                "file_count": len(files),
                "has_zip": True,
                "zip_url": f"/api/backups/zip?batch={bdir.name}",
                "files": files,
                "zip_cached": has_zip,
            }
        )
    return batches


def run_show_batch(
    ips: list[str],
    command: str,
    creds: dict[str, Any] | None = None,
    profile_id: str | None = None,
) -> dict[str, Any]:
    cmd = enforce_show_only(command)
    clean_ips = [ip.strip() for ip in ips if ip and ip.strip()]
    if not clean_ips:
        raise ValueError("Select or enter at least 1 device IP.")

    def _run_one(ip: str) -> dict[str, Any]:
        t0 = time.time()
        sw = get_device_by_ip(ip)
        rec = {
            "ip": ip,
            "hostname": sw["hostname"] if sw else ip,
            "site": get_site_meta(sw["site_code"])["name"] if sw else "",
            "ok": False,
            "output": "",
            "error": "",
        }
        try:
            conn, _dtype = connect_device(ip, creds=creds, profile_id=profile_id)
            try:
                rec["output"] = conn.send_command(cmd, read_timeout=45)
                rec["ok"] = True
            finally:
                conn.disconnect()
        except Exception as e:
            rec["error"] = str(e)
        rec["elapsed_sec"] = round(time.time() - t0, 2)
        return rec

    results: list[dict[str, Any]] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=10) as ex:
        for res in ex.map(_run_one, clean_ips):
            results.append(res)

    return {
        "command": cmd,
        "total": len(results),
        "success": sum(1 for r in results if r["ok"]),
        "results": results,
    }


def _poll_neighbors_one(
    ip: str, creds: dict[str, Any] | None, profile_id: str | None
) -> dict[str, Any]:
    dev = get_device_by_ip(ip) or {}
    rec: dict[str, Any] = {
        "ip": ip,
        "hostname": dev.get("hostname", ip),
        "model": dev.get("model", ""),
        "role": dev.get("role", "Access / Dist (L2)"),
        "icon": dev.get("icon", ""),
        "ok": False,
        "error": "",
        "neighbors": [],
    }
    try:
        conn, dtype = connect_device(ip, creds=creds, profile_id=profile_id)
        try:
            if dtype == "mikrotik_routeros":
                id_raw = _safe_send(conn, "/system identity print", 20)
                m = re.search(r"name:\s*(\S+)", id_raw)
                if m:
                    rec["hostname"] = m.group(1)
                nb_raw = _safe_send(conn, "/ip neighbor print detail", 25)
                for lport, info in parse_mikrotik_neighbors(nb_raw).items():
                    rec["neighbors"].append(
                        {
                            "local_port": lport,
                            "remote_port": info["remote_port"],
                            "remote_name": info["name"],
                            "remote_ip": info["ip"],
                            "remote_model": info["platform"],
                            "protocol": info["protocol"],
                        }
                    )
                rec["ok"] = True
                return rec

            if dtype == "aruba_aoscx":
                hn = _safe_send(conn, "show hostname", 20).strip()
                cdp_raw = _safe_send(conn, "show cdp neighbor-info detail", 25)
                lldp_raw = _safe_send(conn, "show lldp neighbor-info detail", 25)
            else:
                hn = parse_hostname(_safe_send(conn, "show running-config | include ^hostname", 20))
                cdp_raw = _safe_send(conn, "show cdp neighbors detail", 25)
                lldp_raw = _safe_send(conn, "show lldp neighbors detail", 25)
            if hn and hn != "UNKNOWN":
                rec["hostname"] = hn
            cdp_map = parse_cdp(cdp_raw)
            lldp_map = parse_lldp(lldp_raw)
            seen_ports: set[str] = set()
            for lport, info in cdp_map.items():
                rname = info["name"].split(".")[0].strip()
                if not rname:
                    continue
                seen_ports.add(lport)
                rec["neighbors"].append(
                    {
                        "local_port": lport,
                        "remote_port": short_intf(info["remote_port"]),
                        "remote_name": rname,
                        "remote_ip": info.get("ip", ""),
                        "remote_model": info.get("platform", ""),
                        "protocol": "CDP",
                    }
                )
            for lport, info in lldp_map.items():
                if lport in seen_ports:
                    continue
                rname = info["name"].split(".")[0].strip()
                if not rname:
                    continue
                rec["neighbors"].append(
                    {
                        "local_port": lport,
                        "remote_port": short_intf(info["remote_port"]),
                        "remote_name": rname,
                        "remote_ip": info.get("ip", ""),
                        "remote_model": info.get("description", "")[:32],
                        "protocol": "LLDP",
                    }
                )
            rec["ok"] = True
        finally:
            conn.disconnect()
    except Exception as e:
        rec["error"] = str(e)
    return rec


def discover_topology(
    ips: list[str] | None = None,
    site_code: str = "",
    title: str = "",
    theme: str = "light",
    mode: str = "saved",
    include_aps: bool = False,
    save: bool = False,
    creds: dict[str, Any] | None = None,
    profile_id: str | None = None,
) -> dict[str, Any]:
    ws = get_workspace_snapshot()
    sc = (site_code or "").strip().upper()
    smeta = get_site_meta(sc) if sc else {"name": "All Sites", "code": ""}
    nodes_map: dict[str, dict[str, Any]] = {}
    links: list[dict[str, Any]] = []
    warnings: list[str] = []

    def _add_node(key: str, data: dict[str, Any]) -> None:
        k = key.strip().lower()
        if not k:
            return
        if k in nodes_map:
            for field in ("ip", "model", "role", "icon"):
                if not nodes_map[k].get(field) and data.get(field):
                    nodes_map[k][field] = data[field]
            return
        nodes_map[k] = data

    if mode == "saved":
        devs = [d for d in ws["devices"] if not sc or d.get("site_code", "").upper() == sc]
        if ips:
            ip_set = {x.strip() for x in ips if x.strip()}
            devs = [d for d in devs if d.get("ip") in ip_set]
        for d in devs:
            _add_node(
                d["hostname"],
                {
                    "id": d["hostname"],
                    "hostname": d["hostname"],
                    "ip": d.get("ip", ""),
                    "model": d.get("model", ""),
                    "role": d.get("role", ""),
                    "icon": d.get("icon", ""),
                },
            )
        site_links = [l for l in ws["links"] if not sc or l.get("site_code", "").upper() == sc]
        for lk in site_links:
            da = re.sub(r"\s*\([^)]*\)", "", lk.get("device_a", "")).strip()
            db = re.sub(r"\s*\([^)]*\)", "", lk.get("device_b", "")).strip()
            if not da or not db:
                continue
            _add_node(da, {"id": da, "hostname": da, "ip": "", "model": "", "role": ""})
            _add_node(db, {"id": db, "hostname": db, "ip": "", "model": "", "role": ""})
            links.append(
                {
                    "from": da,
                    "to": db,
                    "port_a": lk.get("port_a", ""),
                    "port_b": lk.get("port_b", ""),
                    "label": lk.get("media", ""),
                    "category": lk.get("category", ""),
                }
            )
        if include_aps:
            aps = [a for a in ws.get("access_points", []) if not sc or a.get("site_code", "").upper() == sc]
            for ap in aps:
                ap_name = ap.get("name", "")
                if not ap_name:
                    continue
                is_off = "off" in str(ap.get("status", "")).lower() or "down" in str(ap.get("status", "")).lower()
                _add_node(
                    ap_name,
                    {
                        "id": ap_name,
                        "hostname": ap_name,
                        "ip": ap.get("ip", ""),
                        "model": ap.get("model", "Access Point"),
                        "role": "Access Point",
                        "icon": "aruba-ap-off" if is_off else "aruba-ap",
                    },
                )
                sw_name = ap.get("switch", "")
                if sw_name:
                    links.append(
                        {
                            "from": sw_name,
                            "to": ap_name,
                            "port_a": ap.get("port", ""),
                            "port_b": "eth0",
                            "label": ap.get("speed", ""),
                            "category": "AP",
                        }
                    )
        final_title = title or f"{smeta['name']} ({sc or 'Workspace'}) — Network Topology"
        source_lbl = "saved-links"
    else:
        target_ips = [x.strip() for x in (ips or []) if x and x.strip()]
        if not target_ips and sc:
            target_ips = [
                d["ip"]
                for d in ws["devices"]
                if d.get("site_code", "").upper() == sc and d.get("ssh_supported", True)
            ]
        if not target_ips:
            raise ValueError("Select at least 1 SSH-reachable device for live CDP/LLDP discovery.")

        poll_results: list[dict[str, Any]] = []
        with concurrent.futures.ThreadPoolExecutor(max_workers=10) as ex:
            futs = [ex.submit(_poll_neighbors_one, ip, creds, profile_id) for ip in target_ips]
            for fut in futs:
                poll_results.append(fut.result())

        for pr in poll_results:
            _add_node(
                pr["hostname"],
                {
                    "id": pr["hostname"],
                    "hostname": pr["hostname"],
                    "ip": pr["ip"],
                    "model": pr["model"],
                    "role": pr["role"],
                    "icon": pr["icon"],
                },
            )
            if not pr["ok"]:
                warnings.append(f"{pr['hostname']} ({pr['ip']}): {pr['error']}")
                continue
            for nb in pr["neighbors"]:
                rn = nb["remote_name"]
                if not include_aps and re.search(r"-AP\d+", rn, re.I):
                    continue
                _add_node(
                    rn,
                    {
                        "id": rn,
                        "hostname": rn,
                        "ip": nb["remote_ip"],
                        "model": nb["remote_model"],
                        "role": "",
                        "icon": "",
                    },
                )
                links.append(
                    {
                        "from": pr["hostname"],
                        "to": rn,
                        "port_a": nb["local_port"],
                        "port_b": nb["remote_port"],
                        "label": nb["protocol"],
                        "category": "CDP/LLDP",
                    }
                )
        final_title = title or f"Live Discovery — {smeta['name'] if sc else f'{len(target_ips)} Devices'}"
        source_lbl = "live-discovery"

    nodes = list(nodes_map.values())
    svg = render_topology_svg(
        title=final_title,
        nodes=nodes,
        links=links,
        theme=theme,
    )
    saved_meta = None
    if save:
        saved_meta = save_generated_topology(
            title=final_title,
            svg_text=svg,
            site_code=sc,
            source=source_lbl,
            node_count=len(nodes),
            link_count=len(links),
            theme=theme,
        )
    return {
        "title": final_title,
        "site_code": sc,
        "mode": mode,
        "theme": theme,
        "node_count": len(nodes),
        "link_count": len(links),
        "warnings": warnings,
        "svg": svg,
        "saved": saved_meta,
    }
