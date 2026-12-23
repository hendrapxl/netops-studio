"""Read-only multi-vendor SSH operations, parsers, config diffing, backups, and full live topology discovery."""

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
    enrich_device_metadata,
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
# Hardware, PoE, Interface & Endpoint Classification Parsers
# ---------------------------------------------------------------------------
def parse_version_info(txt: str, dtype: str = "cisco_ios") -> dict[str, str]:
    info = {"model": "", "os": "", "sn": "", "uptime": ""}
    t = txt or ""
    if dtype == "mikrotik_routeros":
        m = re.search(r"board-name:\s*(.+)", t, re.I)
        if m:
            info["model"] = m.group(1).strip()
        m = re.search(r"version:\s*(\S+)", t, re.I)
        if m:
            info["os"] = f"RouterOS {m.group(1).strip()}"
        m = re.search(r"uptime:\s*(\S+)", t, re.I)
        if m:
            info["uptime"] = m.group(1).strip()
        return info
    if dtype == "fortinet":
        m = re.search(r"Version:\s*(\S+\s+v[\d.]+[^\n]*)", t, re.I)
        if m:
            info["os"] = m.group(1).strip()[:32]
        m = re.search(r"Serial-Number:\s*(\S+)", t, re.I)
        if m:
            info["sn"] = m.group(1).strip()
        return info
    if dtype == "aruba_aoscx":
        m = re.search(r"Product Name\s*:\s*(.+)", t, re.I)
        if m:
            info["model"] = m.group(1).strip()
        m = re.search(r"Version\s*:\s*(\S+)", t, re.I)
        if m:
            info["os"] = m.group(1).strip()
        m = re.search(r"Serial Number\s*:\s*(\S+)", t, re.I)
        if m:
            info["sn"] = m.group(1).strip()
        return info

    # Cisco IOS / IOS-XE / NX-OS / Arista / generic
    m_mod = re.search(r"Model [Nn]umber\s*:\s*(\S+)", t)
    if not m_mod:
        m_mod = re.search(r"cisco\s+(WS-C\S+|C\d{4}\S*|ISR\S+|ASR\S+|N\dK\S+)", t, re.I)
    if m_mod:
        info["model"] = m_mod.group(1).strip()

    m_os = re.search(r"Version\s+([0-9][^\s,]+)", t)
    if m_os:
        prefix = "IOS-XE " if "ios-xe" in t.lower() else ("NX-OS " if "nx-os" in t.lower() else "IOS ")
        info["os"] = f"{prefix}{m_os.group(1).strip()}"

    m_sn = re.search(r"System [Ss]erial [Nn]umber\s*:\s*(\S+)", t)
    if not m_sn:
        m_sn = re.search(r"Processor board ID\s+(\S+)", t)
    if m_sn:
        info["sn"] = m_sn.group(1).strip()

    m_up = re.search(r"uptime is\s+(.+)", t, re.I)
    if m_up:
        info["uptime"] = m_up.group(1).strip()
    return info


def parse_poe_budget(txt: str) -> dict[str, float]:
    out = {"available_w": 0.0, "used_w": 0.0, "remaining_w": 0.0}
    m = re.search(
        r"Available:\s*([\d.]+)\s*\(w\).*?Used:\s*([\d.]+)\s*\(w\).*?Remaining:\s*([\d.]+)\s*\(w\)",
        txt or "",
        re.I | re.S,
    )
    if m:
        out["available_w"] = float(m.group(1))
        out["used_w"] = float(m.group(2))
        out["remaining_w"] = float(m.group(3))
        return out
    # Alternate table format (e.g. 2960X/3850 stack)
    m2 = re.search(r"^\s*\d+\s+([\d.]+)\s+([\d.]+)\s+([\d.]+)\s*$", txt or "", re.M)
    if m2:
        out["available_w"] = float(m2.group(1))
        out["used_w"] = float(m2.group(2))
        out["remaining_w"] = float(m2.group(3))
    return out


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
        status = "disabled" if "X" in flags else ("connected" if "R" in flags else "notconnect")
        m_type = re.search(r"type=(\S+)", line)
        m_comment = re.search(r'comment="([^"]*)"', line)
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
        idm = re.search(r'identity="?([^"\n]+?)"?(?:\s+\w+=|\n|$)', blk)
        adm = re.search(r"address=(\d+\.\d+\.\d+\.\d+)", blk)
        plm = re.search(r'platform="?([^"\n]+?)"?(?:\s+\w+=|\n|$)', blk)
        inm = re.search(r'interface-name="?([^"\n]+?)"?(?:\s+\w+=|\n|$)', blk)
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


def _short_vendor(vendor: str) -> str:
    if not vendor:
        return ""
    v = vendor.strip()
    for pat, rep in (
        ("Hangzhou Hikvision", "Hikvision"),
        ("Zhejiang Dahua", "Dahua"),
        ("Zhejiang Uniview", "Uniview"),
        ("Aruba, a Hewlett Packard", "Aruba HPE"),
        ("Hewlett Packard Enterprise", "HPE"),
        ("Hewlett Packard", "HP"),
        ("Seiko Epson", "Epson"),
        ("Routerboard.com", "MikroTik"),
        ("Realtek Semiconductor", "Realtek"),
        ("Intel Corporate", "Intel"),
        ("LCFC / Lenovo", "Lenovo"),
        ("ASUSTek COMPUTER", "ASUS"),
        ("GIGA-BYTE TECHNOLOGY", "Gigabyte"),
        ("Micro-Star INTL", "MSI"),
        ("Yealink (Xiamen)", "Yealink"),
        ("Grandstream Networks", "Grandstream"),
        ("Axis Communications", "Axis"),
        ("TP-LINK TECHNOLOGIES", "TP-Link"),
        ("Ubiquiti Inc", "Ubiquiti"),
        ("Cisco Systems", "Cisco"),
        ("Brother Industries", "Brother"),
        ("Zebra Technologies", "Zebra"),
        ("Canon Inc", "Canon"),
        ("Ricoh Company", "Ricoh"),
        ("Kyocera", "Kyocera"),
        ("Synology", "Synology"),
        ("QNAP", "QNAP"),
        ("VMware", "VMware"),
        ("Dell Inc", "Dell"),
        ("Apple, Inc", "Apple"),
        ("HP Inc", "HP"),
    ):
        if pat.lower() in v.lower():
            return rep
    return v.split(",")[0][:22]


def classify_endpoint(
    cdp: dict[str, str] | None,
    lldp: dict[str, str] | None,
    macs: list[dict[str, str]],
    poe: dict[str, str] | None,
    desc: str = "",
    vlan: str = "",
    port: str = "",
) -> dict[str, str]:
    """Classify a connected port device into AP / CCTV / PC / Phone / Printer / Server / Switch / Device."""
    desc_l = (desc or "").lower()
    poe_on = bool(poe and poe.get("oper") == "on")

    # 1. CDP / LLDP neighbors take priority
    if cdp:
        blob = f"{cdp.get('name', '')} {cdp.get('platform', '')} {desc_l}".lower()
        short_name = cdp.get("name", "").split(".")[0]
        if any(k in blob for k in ("air-", "ap-", "aruba", "uap", "unifi", "ruckus", "c91", "access point")) or re.search(r"\bap\d+", blob):
            return {"category": "AP", "icon": "aruba-ap", "label": short_name or f"AP ({port})", "vendor": _short_vendor(cdp.get("platform", "")) or "Wi-Fi AP", "detail": cdp.get("platform", "")}
        if any(k in blob for k in ("phone", "sep", "yealink", "polycom", "grandstream")):
            return {"category": "Phone", "icon": "ip-phone", "label": short_name or f"Phone ({port})", "vendor": cdp.get("platform", "IP Phone"), "detail": cdp.get("platform", "")}
        if "core" in blob or "6300" in blob or "3850" in blob or "9300" in blob:
            return {"category": "Switch", "icon": "sw-core", "label": short_name, "vendor": cdp.get("platform", ""), "detail": cdp.get("platform", "")}
        if any(k in blob for k in ("router", "mikrotik", "isr", "asr", "edgeconnect")):
            return {"category": "Router", "icon": "router-box", "label": short_name, "vendor": cdp.get("platform", ""), "detail": cdp.get("platform", "")}
        return {"category": "Switch", "icon": "sw-l2", "label": short_name, "vendor": cdp.get("platform", ""), "detail": cdp.get("platform", "")}

    if lldp and (lldp.get("name") or lldp.get("description")):
        blob = f"{lldp.get('name', '')} {lldp.get('description', '')} {desc_l}".lower()
        short_name = (lldp.get("name") or "").split(".")[0] or f"LLDP ({port})"
        if any(k in blob for k in ("core", "jl6", "6300", "6200", "6400", "8325")):
            return {"category": "Switch", "icon": "sw-core", "label": short_name, "vendor": lldp.get("description", "")[:28], "detail": lldp.get("description", "")[:32]}
        if any(k in blob for k in ("switch", "catalyst", "c2960", "c9200", "c9300", "ex2300", "1930")):
            return {"category": "Switch", "icon": "sw-l2", "label": short_name, "vendor": lldp.get("description", "")[:28], "detail": lldp.get("description", "")[:32]}
        if any(k in blob for k in ("aruba", "ap-", "air-", "uap", "unifi", "ruckus", "eap", "wireless", "access point", "aos-8", "aos-10")) or re.search(r"\bap\d+", blob):
            return {"category": "AP", "icon": "aruba-ap", "label": short_name, "vendor": _short_vendor(lldp.get("description", "")) or "Wi-Fi AP", "detail": lldp.get("description", "")[:32]}
        if any(k in blob for k in ("phone", "yealink", "polycom", "grandstream", "voip")):
            return {"category": "Phone", "icon": "ip-phone", "label": short_name, "vendor": "IP Phone", "detail": lldp.get("description", "")[:32]}
        if any(k in blob for k in ("hikvision", "dahua", "axis", "uniview", "camera", "cctv")):
            return {"category": "CCTV", "icon": "cctv-cam", "label": short_name, "vendor": _short_vendor(lldp.get("description", "")) or "CCTV", "detail": lldp.get("description", "")[:32]}

    # 2. MAC OUI + PoE + Port description classification
    if not macs:
        if poe_on:
            return {"category": "PoE Device", "icon": "endpoint-generic", "label": desc or f"PoE ({port})", "vendor": "PoE Active", "detail": f"{poe.get('watts')}W"}
        return {"category": "", "icon": "", "label": "", "vendor": "", "detail": ""}

    if len(macs) > 3 and vlan != "trunk":
        return {
            "category": "Hub/Switch",
            "icon": "sw-l2",
            "label": desc or f"Multi-MAC ({port})",
            "vendor": f"{len(macs)} MACs",
            "detail": f"{len(macs)} learned MACs",
        }

    primary = macs[0]
    raw_vendor = primary.get("vendor") or ""
    sv = _short_vendor(raw_vendor)
    vblob = f"{raw_vendor} {desc_l}".lower()

    if any(k in vblob for k in ("hikvision", "dahua", "axis", "uniview", "hanwha", "bosch", "vivotek", "tiandy", "ezviz", "imou", "reolink", "foscam", "cctv", "camera", "ipcam", "nvr")):
        return {"category": "CCTV", "icon": "cctv-cam", "label": desc or f"CCTV {port}", "vendor": sv or "IP Camera", "detail": primary["mac"]}

    if any(k in vblob for k in ("aruba", "ruckus", "ubiquiti", "meraki", "mist", "aerohive", "cambium", "wifi", "wlan", "access point")) or re.search(r"\bap\b|ap[-_]", desc_l):
        return {"category": "AP", "icon": "aruba-ap", "label": desc or f"AP {port}", "vendor": sv or "Wi-Fi AP", "detail": primary["mac"]}

    if any(k in vblob for k in ("yealink", "polycom", "grandstream", "avaya", "fanvil", "mitel", "snom", "ip phone", "voip", "telp")):
        return {"category": "Phone", "icon": "ip-phone", "label": desc or f"Phone {port}", "vendor": sv or "IP Phone", "detail": primary["mac"]}

    if any(k in vblob for k in ("epson", "canon", "brother", "zebra", "xerox", "ricoh", "kyocera", "lexmark", "konica", "honeywell", "sato", "printer", "print")):
        return {"category": "Printer", "icon": "printer-box", "label": desc or f"Printer {port}", "vendor": sv or "Printer", "detail": primary["mac"]}

    if any(k in vblob for k in ("vmware", "synology", "qnap", "supermicro", "super micro", "proxmox", "server", "esxi", "nas")):
        return {"category": "Server", "icon": "server-box", "label": desc or f"Server {port}", "vendor": sv or "Server", "detail": primary["mac"]}

    if any(k in vblob for k in ("intel", "realtek", "dell", "lenovo", "lcfc", "asus", "gigabyte", "giga-byte", "msi", "micro-star", "apple", "acer", "hp inc", "hewlett packard", "microsoft", "quanta", "compal", "wistron", "foxconn", "liteon", "azurewave", "tp-link", "pc ", "desktop", "laptop", "workstation", "user")):
        return {"category": "PC", "icon": "pc-workstation", "label": desc or f"PC {port}", "vendor": sv or "PC/Client", "detail": primary["mac"]}

    return {
        "category": "AP" if poe_on else "Device",
        "icon": "aruba-ap" if poe_on and any(k in desc_l for k in ("ap", "wifi", "wlan")) else "endpoint-generic",
        "label": desc or f"Host {port}",
        "vendor": sv or "Unknown OUI",
        "detail": primary["mac"],
    }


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
                "version": "show version",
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

    vinfo = parse_version_info(raw["version"], dtype)
    poe_budget = parse_poe_budget(raw["poe"])
    enrich_device_metadata(ip, model=vinfo["model"], ios=vinfo["os"], sn=vinfo["sn"], hostname=hn)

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
        cls = (
            classify_endpoint(cd, ll, macs, po, desc=row.get("name", ""), vlan=row.get("vlan", ""), port=p)
            if row["status"] == "connected"
            else {"category": "", "icon": "", "label": "", "vendor": "", "detail": ""}
        )
        neighbor = ""
        if cd:
            neighbor = f"{cd.get('protocol', 'CDP')}: {cd['name'].split('.')[0]} [{short_intf(cd['remote_port'])}]"
        elif ll and ll["name"]:
            neighbor = f"LLDP: {ll['name'].split('.')[0]} [{short_intf(ll['remote_port'])}]"
        elif macs and len(macs) <= 2:
            v = _short_vendor(macs[0]["vendor"])
            neighbor = f"MAC: {macs[0]['mac']}" + (f" ({v})" if v else "")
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
                "device_type_tag": cls["category"],
                "device_icon": cls["icon"],
                "neighbor_summary": neighbor,
            }
        )

    return {
        "ip": ip,
        "hostname": hn,
        "device_type": dtype,
        "clock": raw["clock"].strip(),
        "device_info": {
            "model": vinfo["model"] or dev.get("model", ""),
            "os": vinfo["os"] or dev.get("ios", ""),
            "sn": vinfo["sn"] or dev.get("sn", ""),
            "uptime": vinfo["uptime"],
            "poe_budget": poe_budget,
        },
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
        "ios": dev.get("ios", ""),
        "sn": dev.get("sn", ""),
        "role": dev.get("role", "Access / Dist (L2)"),
        "icon": dev.get("icon", ""),
        "ports_summary": "",
        "poe_summary": "",
        "ok": False,
        "error": "",
        "neighbors": [],
        "endpoints": [],
    }
    try:
        conn, dtype = connect_device(ip, creds=creds, profile_id=profile_id)
        try:
            if dtype == "mikrotik_routeros":
                id_raw = _safe_send(conn, "/system identity print", 20)
                ver_raw = _safe_send(conn, "/system resource print", 20)
                st_raw = _safe_send(conn, "/interface print terse", 25)
                nb_raw = _safe_send(conn, "/ip neighbor print detail", 25)
                m = re.search(r"name:\s*(\S+)", id_raw)
                if m:
                    rec["hostname"] = m.group(1)
                vi = parse_version_info(ver_raw, dtype)
                rec["model"] = vi["model"] or rec["model"]
                rec["ios"] = vi["os"] or rec["ios"]
                st_rows = parse_mikrotik_interfaces(st_raw)
                up_cnt = sum(1 for r in st_rows if r["status"] == "connected")
                rec["ports_summary"] = f"{up_cnt}/{len(st_rows)} Up" if st_rows else ""
                for lport, info in parse_mikrotik_neighbors(nb_raw).items():
                    cls = classify_endpoint(
                        {"name": info["name"], "platform": info["platform"]}, None, [], None, port=lport
                    )
                    rec["neighbors"].append(
                        {
                            "local_port": lport,
                            "remote_port": info["remote_port"],
                            "remote_name": info["name"],
                            "remote_ip": info["ip"],
                            "remote_model": info["platform"],
                            "remote_icon": cls["icon"],
                            "vlan": "",
                            "poe_watts": "",
                            "protocol": info["protocol"],
                        }
                    )
                enrich_device_metadata(ip, model=rec["model"], ios=rec["ios"], sn=rec["sn"], hostname=rec["hostname"])
                rec["ok"] = True
                return rec

            if dtype == "aruba_aoscx":
                hn = _safe_send(conn, "show hostname", 20).strip()
                ver_raw = _safe_send(conn, "show version", 25)
                cdp_raw = _safe_send(conn, "show cdp neighbor-info detail", 25)
                lldp_raw = _safe_send(conn, "show lldp neighbor-info detail", 25)
                st_raw = ""
                poe_raw = ""
                mac_raw = ""
            else:
                hn = parse_hostname(_safe_send(conn, "show running-config | include ^hostname", 20))
                ver_raw = _safe_send(conn, "show version", 30)
                st_raw = _safe_send(conn, "show interfaces status", 25)
                poe_raw = _safe_send(conn, "show power inline", 25)
                cdp_raw = _safe_send(conn, "show cdp neighbors detail", 25)
                lldp_raw = _safe_send(conn, "show lldp neighbors detail", 25)
                mac_raw = _safe_send(conn, "show mac address-table dynamic", 25)

            if hn and hn != "UNKNOWN":
                rec["hostname"] = hn
            vi = parse_version_info(ver_raw, dtype)
            rec["model"] = vi["model"] or rec["model"]
            rec["ios"] = vi["os"] or rec["ios"]
            rec["sn"] = vi["sn"] or rec["sn"]
            enrich_device_metadata(ip, model=rec["model"], ios=rec["ios"], sn=rec["sn"], hostname=rec["hostname"])

            st_rows = parse_status(st_raw)
            st_map = {short_intf(r["port"]): r for r in st_rows}
            poe_map = {short_intf(k): v for k, v in parse_poe(poe_raw).items()}
            poe_budget = parse_poe_budget(poe_raw)
            cdp_map = parse_cdp(cdp_raw)
            lldp_map = parse_lldp(lldp_raw)
            mac_map = parse_mac_table(mac_raw)

            if st_rows:
                up_cnt = sum(1 for r in st_rows if r["status"] == "connected")
                rec["ports_summary"] = f"{up_cnt}/{len(st_rows)} Up"
            poe_on_cnt = sum(1 for p in poe_map.values() if p["oper"] == "on")
            poe_sum_w = round(sum(float(p["watts"]) for p in poe_map.values() if p["oper"] == "on"), 1)
            if poe_budget["available_w"] > 0:
                rec["poe_summary"] = f"⚡PoE {poe_budget['used_w']:.1f}/{poe_budget['available_w']:.0f}W ({poe_on_cnt}p)"
            elif poe_on_cnt > 0:
                rec["poe_summary"] = f"⚡PoE {poe_sum_w:.1f}W ({poe_on_cnt}p)"

            neighbor_ports: set[str] = set()
            for lport, info in cdp_map.items():
                rname = info["name"].split(".")[0].strip()
                if not rname:
                    continue
                neighbor_ports.add(lport)
                po = poe_map.get(lport)
                st_r = st_map.get(lport, {})
                cls = classify_endpoint(info, None, mac_map.get(lport, []), po, desc=st_r.get("name", ""), vlan=st_r.get("vlan", ""), port=lport)
                rec["neighbors"].append(
                    {
                        "local_port": lport,
                        "remote_port": short_intf(info["remote_port"]),
                        "remote_name": rname,
                        "remote_ip": info.get("ip", ""),
                        "remote_model": info.get("platform", ""),
                        "remote_icon": cls["icon"],
                        "vendor": cls["vendor"],
                        "vlan": st_r.get("vlan", ""),
                        "poe_watts": po["watts"] if po and po["oper"] == "on" else "",
                        "protocol": "CDP",
                    }
                )
            for lport, info in lldp_map.items():
                if lport in neighbor_ports:
                    continue
                rname = info["name"].split(".")[0].strip()
                if not rname:
                    continue
                neighbor_ports.add(lport)
                po = poe_map.get(lport)
                st_r = st_map.get(lport, {})
                cls = classify_endpoint(None, info, mac_map.get(lport, []), po, desc=st_r.get("name", ""), vlan=st_r.get("vlan", ""), port=lport)
                rec["neighbors"].append(
                    {
                        "local_port": lport,
                        "remote_port": short_intf(info["remote_port"]),
                        "remote_name": rname,
                        "remote_ip": info.get("ip", ""),
                        "remote_model": info.get("description", "")[:32],
                        "remote_icon": cls["icon"],
                        "vendor": cls["vendor"],
                        "vlan": st_r.get("vlan", ""),
                        "poe_watts": po["watts"] if po and po["oper"] == "on" else "",
                        "protocol": "LLDP",
                    }
                )

            # Discover ALL remaining connected non-trunk endpoints (AP, CCTV, PC, Phone, Printer, Server, Host)
            for r in st_rows:
                lp = short_intf(r["port"])
                if r["status"] != "connected" or lp in neighbor_ports:
                    continue
                if lp.startswith("Po") or r["vlan"] == "trunk":
                    continue
                macs = mac_map.get(lp, [])
                po = poe_map.get(lp)
                if not macs and not (po and po["oper"] == "on"):
                    continue
                cls = classify_endpoint(None, None, macs, po, desc=r.get("name", ""), vlan=r.get("vlan", ""), port=lp)
                if not cls["icon"]:
                    continue
                rec["endpoints"].append(
                    {
                        "local_port": lp,
                        "label": cls["label"],
                        "category": cls["category"],
                        "icon": cls["icon"],
                        "vendor": cls["vendor"],
                        "mac": macs[0]["mac"] if macs else "",
                        "vlan": r.get("vlan", ""),
                        "speed": r.get("speed", ""),
                        "poe_watts": po["watts"] if po and po["oper"] == "on" else "",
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
    layout: str = "blueprint",
    include_aps: bool = True,
    include_endpoints: bool = True,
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
            for field in ("ip", "model", "ios", "sn", "role", "icon", "vendor", "mac", "ports_summary", "poe_summary"):
                if not nodes_map[k].get(field) and data.get(field):
                    nodes_map[k][field] = data[field]
            return
        nodes_map[k] = data

    if mode == "saved":
        devs = [d for d in ws["devices"] if not sc or d.get("site_code", "").upper() == sc]
        selected_hostnames: set[str] | None = None
        if ips:
            ip_set = {x.strip() for x in ips if x.strip()}
            devs = [d for d in devs if d.get("ip") in ip_set]
            selected_hostnames = {d["hostname"].lower() for d in devs}
        for d in devs:
            _add_node(
                d["hostname"],
                {
                    "id": d["hostname"],
                    "hostname": d["hostname"],
                    "ip": d.get("ip", ""),
                    "model": d.get("model", ""),
                    "ios": d.get("ios", ""),
                    "sn": d.get("sn", ""),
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
            if selected_hostnames is not None and da.lower() not in selected_hostnames and db.lower() not in selected_hostnames:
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
                sw_name = ap.get("switch", "")
                if selected_hostnames is not None and sw_name.lower() not in selected_hostnames:
                    continue
                is_off = "off" in str(ap.get("status", "")).lower() or "down" in str(ap.get("status", "")).lower()
                poe_raw = str(ap.get("poe", "")).replace("W", "").strip()
                _add_node(
                    ap_name,
                    {
                        "id": ap_name,
                        "hostname": ap_name,
                        "ip": ap.get("ip", ""),
                        "model": ap.get("model", "Access Point"),
                        "role": "Access Point",
                        "vendor": "Wi-Fi AP",
                        "icon": "aruba-ap-off" if is_off else "aruba-ap",
                    },
                )
                if sw_name:
                    links.append(
                        {
                            "from": sw_name,
                            "to": ap_name,
                            "port_a": ap.get("port", ""),
                            "port_b": "eth0",
                            "label": ap.get("speed", ""),
                            "poe_watts": poe_raw if poe_raw.replace(".", "", 1).isdigit() else "",
                            "category": "AP",
                        }
                    )
        if selected_hostnames is not None and len(devs) == 1:
            final_title = title or f"{devs[0]['hostname']} ({devs[0]['ip']}) — Network Topology"
        else:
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
        if not target_ips and not sc:
            target_ips = [d["ip"] for d in ws["devices"] if d.get("ssh_supported", True)]
        if not target_ips:
            raise ValueError("Add or select at least 1 SSH-reachable device for live discovery.")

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
                    "ios": pr["ios"],
                    "sn": pr["sn"],
                    "role": pr["role"],
                    "icon": pr["icon"],
                    "ports_summary": pr["ports_summary"],
                    "poe_summary": pr["poe_summary"],
                },
            )
            if not pr["ok"]:
                warnings.append(f"{pr['hostname']} ({pr['ip']}): {pr['error']}")
                continue

            for nb in pr["neighbors"]:
                rn = nb["remote_name"]
                r_icon = nb.get("remote_icon", "")
                is_ap_nb = r_icon in ("aruba-ap", "aruba-ap-off") or bool(re.search(r"-AP\d+", rn, re.I))
                if is_ap_nb and not include_aps:
                    continue
                _add_node(
                    rn,
                    {
                        "id": rn,
                        "hostname": rn,
                        "ip": nb["remote_ip"],
                        "model": nb["remote_model"],
                        "vendor": nb.get("vendor", ""),
                        "role": "Access Point" if is_ap_nb else "",
                        "icon": r_icon,
                    },
                )
                links.append(
                    {
                        "from": pr["hostname"],
                        "to": rn,
                        "port_a": nb["local_port"],
                        "port_b": nb["remote_port"],
                        "vlan": nb.get("vlan", ""),
                        "poe_watts": nb.get("poe_watts", ""),
                        "label": nb["protocol"],
                        "category": "AP" if is_ap_nb else "CDP/LLDP",
                    }
                )

            if include_endpoints:
                for ep in pr["endpoints"]:
                    is_ap_ep = ep["icon"] in ("aruba-ap", "aruba-ap-off")
                    if is_ap_ep and not include_aps:
                        continue
                    nid = f"{pr['hostname']}__{ep['local_port']}"
                    _add_node(
                        nid,
                        {
                            "id": nid,
                            "hostname": ep["label"],
                            "ip": "",
                            "mac": ep["mac"],
                            "vendor": f"{ep['category']} · {ep['vendor']}".strip(" ·"),
                            "role": ep["category"],
                            "icon": ep["icon"],
                        },
                    )
                    links.append(
                        {
                            "from": pr["hostname"],
                            "to": nid,
                            "port_a": ep["local_port"],
                            "port_b": "",
                            "vlan": ep["vlan"],
                            "poe_watts": ep["poe_watts"],
                            "label": ep["speed"],
                            "category": ep["category"],
                        }
                    )

        if len(target_ips) == 1 and poll_results:
            final_title = title or f"Live Discovery — {poll_results[0]['hostname']} ({target_ips[0]})"
        else:
            final_title = title or f"Live Discovery — {smeta['name'] if sc else f'{len(target_ips)} Device(s)'}"
        source_lbl = "live-discovery"

    nodes = list(nodes_map.values())
    svg = render_topology_svg(
        title=final_title,
        nodes=nodes,
        links=links,
        theme=theme,
        layout=layout,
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


def _parse_vlan_brief_list(txt: str, dtype: str = "cisco_ios") -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    if dtype == "mikrotik_routeros":
        for line in (txt or "").splitlines():
            m_id = re.search(r"vlan-id=(\d+)", line)
            m_name = re.search(r"name=(\S+)", line)
            if m_id:
                out.append({"vlan_id": m_id.group(1), "name": m_name.group(1) if m_name else f"VLAN{m_id.group(1)}", "status": "active"})
        return out
    for line in (txt or "").splitlines():
        m = re.match(r"^(\d+)\s+(\S+)\s+(active|act/unsup|suspend)\b", line, re.I)
        if m:
            vid = int(m.group(1))
            if vid in (1002, 1003, 1004, 1005):
                continue
            out.append({"vlan_id": str(vid), "name": m.group(2).strip(), "status": m.group(3).lower()})
    return out


def _parse_stp_mode(txt: str) -> str:
    m = re.search(r"Switch is in\s+(\S+)\s+mode", txt or "", re.I)
    if m:
        return m.group(1).strip()
    m2 = re.search(r"spanning-tree mode\s+(\S+)", txt or "", re.I)
    return m2.group(1).strip() if m2 else ""


def poll_device_for_report(
    ip: str,
    creds: dict[str, Any] | None = None,
    profile_id: str | None = None,
) -> dict[str, Any]:
    """Read-only comprehensive poll for Excel/PDF technical report generation."""
    dev = get_device_by_ip(ip) or {}
    res: dict[str, Any] = {
        "ip": ip,
        "site_code": dev.get("site_code", ""),
        "role": dev.get("role", "Access / Dist (L2)"),
        "hostname": dev.get("hostname", ip),
        "device_type": get_device_type(ip),
        "model": dev.get("model", ""),
        "ios": dev.get("ios", ""),
        "sn": dev.get("sn", ""),
        "uptime": "",
        "stp_mode": "",
        "clock": "",
        "icon": dev.get("icon", ""),
        "poe_budget": {"available_w": 0.0, "used_w": 0.0, "remaining_w": 0.0},
        "ports_summary": "",
        "poe_summary": "",
        "ports": [],
        "vlans": [],
        "neighbors": [],
        "endpoints": [],
        "ok": False,
        "error": "",
    }
    try:
        conn, dtype = connect_device(ip, creds=creds, profile_id=profile_id)
        res["device_type"] = dtype
        try:
            if dtype == "mikrotik_routeros":
                clk = _safe_send(conn, "/system clock print", 20)
                id_raw = _safe_send(conn, "/system identity print", 20)
                ver_raw = _safe_send(conn, "/system resource print", 25)
                st_raw = _safe_send(conn, "/interface print terse", 25)
                vl_raw = _safe_send(conn, "/interface vlan print", 25)
                nb_raw = _safe_send(conn, "/ip neighbor print detail", 25)
                m = re.search(r"name:\s*(\S+)", id_raw)
                if m:
                    res["hostname"] = m.group(1)
                vi = parse_version_info(ver_raw, dtype)
                res["clock"] = clk.strip().splitlines()[0] if clk.strip() else ""
                res["model"] = vi["model"] or res["model"]
                res["ios"] = vi["os"] or res["ios"]
                res["uptime"] = vi["uptime"]
                st_rows = parse_mikrotik_interfaces(st_raw)
                up_cnt = sum(1 for r in st_rows if r["status"] == "connected")
                res["ports_summary"] = f"{up_cnt}/{len(st_rows)} Up" if st_rows else ""
                res["vlans"] = _parse_vlan_brief_list(vl_raw, dtype)
                for lport, info in parse_mikrotik_neighbors(nb_raw).items():
                    cls = classify_endpoint({"name": info["name"], "platform": info["platform"]}, None, [], None, port=lport)
                    res["neighbors"].append({
                        "local_port": lport,
                        "remote_port": info["remote_port"],
                        "remote_name": info["name"],
                        "remote_ip": info["ip"],
                        "remote_model": info["platform"],
                        "remote_icon": cls["icon"],
                        "vendor": cls["vendor"],
                        "vlan": "",
                        "poe_watts": "",
                        "protocol": info["protocol"],
                    })
                for r in st_rows:
                    res["ports"].append({**r, "poe_watts": "", "device_type_tag": "", "neighbor_summary": "", "macs": []})
                enrich_device_metadata(ip, model=res["model"], ios=res["ios"], sn=res["sn"], hostname=res["hostname"])
                res["ok"] = True
                return res

            if dtype == "aruba_aoscx":
                clk = _safe_send(conn, "show clock", 20)
                hn = _safe_send(conn, "show hostname", 20).strip()
                ver_raw = _safe_send(conn, "show version", 25)
                stp_raw = _safe_send(conn, "show spanning-tree summary", 20)
                vl_raw = _safe_send(conn, "show vlan", 25)
                cdp_raw = _safe_send(conn, "show cdp neighbor-info detail", 25)
                lldp_raw = _safe_send(conn, "show lldp neighbor-info detail", 25)
                st_raw = ""
                poe_raw = ""
                mac_raw = ""
            else:
                clk = _safe_send(conn, "show clock", 20)
                hn = parse_hostname(_safe_send(conn, "show running-config | include ^hostname", 20))
                ver_raw = _safe_send(conn, "show version", 30)
                stp_raw = _safe_send(conn, "show spanning-tree summary", 20)
                st_raw = _safe_send(conn, "show interfaces status", 25)
                vl_raw = _safe_send(conn, "show vlan brief", 25)
                poe_raw = _safe_send(conn, "show power inline", 25)
                cdp_raw = _safe_send(conn, "show cdp neighbors detail", 25)
                lldp_raw = _safe_send(conn, "show lldp neighbors detail", 25)
                mac_raw = _safe_send(conn, "show mac address-table dynamic", 25)

            res["clock"] = clk.strip()
            if hn and hn != "UNKNOWN":
                res["hostname"] = hn
            vi = parse_version_info(ver_raw, dtype)
            res["model"] = vi["model"] or res["model"]
            res["ios"] = vi["os"] or res["ios"]
            res["sn"] = vi["sn"] or res["sn"]
            res["uptime"] = vi["uptime"]
            res["stp_mode"] = _parse_stp_mode(stp_raw)
            res["vlans"] = _parse_vlan_brief_list(vl_raw, dtype)
            enrich_device_metadata(ip, model=res["model"], ios=res["ios"], sn=res["sn"], hostname=res["hostname"])

            st_rows = parse_status(st_raw)
            st_map = {short_intf(r["port"]): r for r in st_rows}
            poe_map = {short_intf(k): v for k, v in parse_poe(poe_raw).items()}
            poe_budget = parse_poe_budget(poe_raw)
            res["poe_budget"] = poe_budget
            cdp_map = parse_cdp(cdp_raw)
            lldp_map = parse_lldp(lldp_raw)
            mac_map = parse_mac_table(mac_raw)

            if st_rows:
                up_cnt = sum(1 for r in st_rows if r["status"] == "connected")
                res["ports_summary"] = f"{up_cnt}/{len(st_rows)} Up"
            poe_on_cnt = sum(1 for p in poe_map.values() if p["oper"] == "on")
            poe_sum_w = round(sum(float(p["watts"]) for p in poe_map.values() if p["oper"] == "on"), 1)
            if poe_budget["available_w"] > 0:
                res["poe_summary"] = f"⚡PoE {poe_budget['used_w']:.1f}/{poe_budget['available_w']:.0f}W ({poe_on_cnt}p)"
            elif poe_on_cnt > 0:
                res["poe_summary"] = f"⚡PoE {poe_sum_w:.1f}W ({poe_on_cnt}p)"

            nb_ports: set[str] = set()
            for lport, info in cdp_map.items():
                rname = info["name"].split(".")[0].strip()
                if not rname:
                    continue
                nb_ports.add(lport)
                po = poe_map.get(lport)
                st_r = st_map.get(lport, {})
                cls = classify_endpoint(info, None, mac_map.get(lport, []), po, desc=st_r.get("name", ""), vlan=st_r.get("vlan", ""), port=lport)
                res["neighbors"].append({
                    "local_port": lport,
                    "remote_port": short_intf(info["remote_port"]),
                    "remote_name": rname,
                    "remote_ip": info.get("ip", ""),
                    "remote_model": info.get("platform", ""),
                    "remote_icon": cls["icon"],
                    "vendor": cls["vendor"],
                    "vlan": st_r.get("vlan", ""),
                    "poe_watts": po["watts"] if po and po["oper"] == "on" else "",
                    "protocol": "CDP",
                })
            for lport, info in lldp_map.items():
                if lport in nb_ports:
                    continue
                rname = info["name"].split(".")[0].strip()
                if not rname:
                    continue
                nb_ports.add(lport)
                po = poe_map.get(lport)
                st_r = st_map.get(lport, {})
                cls = classify_endpoint(None, info, mac_map.get(lport, []), po, desc=st_r.get("name", ""), vlan=st_r.get("vlan", ""), port=lport)
                res["neighbors"].append({
                    "local_port": lport,
                    "remote_port": short_intf(info["remote_port"]),
                    "remote_name": rname,
                    "remote_ip": info.get("ip", ""),
                    "remote_model": info.get("description", "")[:32],
                    "remote_icon": cls["icon"],
                    "vendor": cls["vendor"],
                    "vlan": st_r.get("vlan", ""),
                    "poe_watts": po["watts"] if po and po["oper"] == "on" else "",
                    "protocol": "LLDP",
                })

            for r in st_rows:
                lp = short_intf(r["port"])
                po = poe_map.get(lp)
                pw = po["watts"] if po and po["oper"] == "on" else ""
                cd = cdp_map.get(lp)
                ll = lldp_map.get(lp)
                macs = mac_map.get(lp, [])
                cls = (
                    classify_endpoint(cd, ll, macs, po, desc=r.get("name", ""), vlan=r.get("vlan", ""), port=lp)
                    if r["status"] == "connected"
                    else {"category": "", "icon": "", "label": "", "vendor": "", "detail": ""}
                )
                if cd:
                    peer_str = f"CDP: {cd['name'].split('.')[0]} [{short_intf(cd['remote_port'])}]"
                elif ll and ll["name"]:
                    peer_str = f"LLDP: {ll['name'].split('.')[0]} [{short_intf(ll['remote_port'])}]"
                elif macs and len(macs) <= 2:
                    v = _short_vendor(macs[0]["vendor"])
                    peer_str = f"{macs[0]['mac']}" + (f" ({v})" if v else "")
                elif macs:
                    peer_str = f"{len(macs)} MACs"
                else:
                    peer_str = ""
                res["ports"].append({
                    **r,
                    "poe_watts": pw,
                    "device_type_tag": cls["category"],
                    "device_icon": cls["icon"],
                    "neighbor_summary": peer_str,
                    "macs": macs[:5],
                })
                if r["status"] == "connected" and lp not in nb_ports and not lp.startswith("Po") and r["vlan"] != "trunk" and (macs or pw):
                    if cls["icon"]:
                        res["endpoints"].append({
                            "local_port": lp,
                            "label": cls["label"],
                            "category": cls["category"],
                            "icon": cls["icon"],
                            "vendor": cls["vendor"],
                            "mac": macs[0]["mac"] if macs else "",
                            "vlan": r.get("vlan", ""),
                            "speed": r.get("speed", ""),
                            "poe_watts": pw,
                        })
            res["ok"] = True
        finally:
            conn.disconnect()
    except Exception as e:
        res["error"] = str(e)
    return res
