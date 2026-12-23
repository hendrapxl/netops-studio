"""Thread-safe JSON workspace storage, credential profiles, batch import, and OUI lookup.

All runtime data lives under the gitignored ``data/`` directory so the repository
stays completely free of client inventories, private IPs, and credentials.
"""

from __future__ import annotations

import csv
import io
import os
import re
import threading
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

import openpyxl

APP_DIR = Path(__file__).resolve().parent
DATA_DIR = Path(os.environ.get("NETOPS_DATA_DIR") or (APP_DIR / "data")).resolve()
BACKUPS_DIR = DATA_DIR / "backups"
TOPOLOGIES_DIR = DATA_DIR / "topologies"
REPORTS_DIR = DATA_DIR / "reports"
OUI_CACHE_DIR = Path(
    os.environ.get("NETOPS_OUI_DIR") or (DATA_DIR / "oui_cache")
).resolve()
LOGS_DIR = APP_DIR / "logs"

WORKSPACE_FILE = DATA_DIR / "workspace.json"
CREDENTIALS_FILE = DATA_DIR / "credentials.json"

VENDOR_CATALOG: list[dict[str, str]] = [
    # Cisco
    {"group": "Cisco", "driver": "cisco_ios", "label": "Cisco IOS / IOS-XE (Catalyst, ISR)"},
    {"group": "Cisco", "driver": "cisco_nxos", "label": "Cisco NX-OS (Nexus)"},
    {"group": "Cisco", "driver": "cisco_xr", "label": "Cisco IOS-XR (ASR/NCS)"},
    {"group": "Cisco", "driver": "cisco_asa", "label": "Cisco ASA Firewall"},
    {"group": "Cisco", "driver": "cisco_ftd", "label": "Cisco FTD / Firepower"},
    {"group": "Cisco", "driver": "cisco_s300", "label": "Cisco SMB (SG/CBS 300/350)"},
    # MikroTik
    {"group": "MikroTik", "driver": "mikrotik_routeros", "label": "MikroTik RouterOS (CCR, RB, CRS)"},
    {"group": "MikroTik", "driver": "mikrotik_switchos", "label": "MikroTik SwOS (CSS/CRS)"},
    # Aruba / HPE
    {"group": "Aruba / HPE", "driver": "aruba_aoscx", "label": "Aruba AOS-CX (6100/6200/6300/8325)"},
    {"group": "Aruba / HPE", "driver": "aruba_os", "label": "Aruba AOS / WLC Controller"},
    {"group": "Aruba / HPE", "driver": "aruba_osswitch", "label": "Aruba AOS-Switch (2530/2540/2930)"},
    {"group": "Aruba / HPE", "driver": "hp_procurve", "label": "HPE / HP ProCurve"},
    {"group": "Aruba / HPE", "driver": "hp_comware", "label": "HPE / H3C Comware"},
    # Security & Firewalls
    {"group": "Security / Firewall", "driver": "fortinet", "label": "Fortinet FortiGate / FortiOS"},
    {"group": "Security / Firewall", "driver": "paloalto_panos", "label": "Palo Alto Networks PAN-OS"},
    {"group": "Security / Firewall", "driver": "checkpoint_gaia", "label": "Check Point Gaia"},
    {"group": "Security / Firewall", "driver": "sophos_sfos", "label": "Sophos SFOS / XG Firewall"},
    # Core & Enterprise Vendors
    {"group": "Juniper", "driver": "juniper_junos", "label": "Juniper Junos (EX/QFX/SRX/MX)"},
    {"group": "Huawei", "driver": "huawei", "label": "Huawei VRP (S57xx/S67xx/CE/AR)"},
    {"group": "Arista", "driver": "arista_eos", "label": "Arista EOS (DCS)"},
    # Ubiquiti
    {"group": "Ubiquiti", "driver": "ubiquiti_edgerouter", "label": "Ubiquiti EdgeRouter (EdgeOS)"},
    {"group": "Ubiquiti", "driver": "ubiquiti_edgeswitch", "label": "Ubiquiti EdgeSwitch"},
    {"group": "Ubiquiti", "driver": "ubiquiti_unifiswitch", "label": "Ubiquiti UniFi Switch (USW)"},
    # Other Switching / Routing / ADC / Linux
    {"group": "Other Vendors", "driver": "ruijie_os", "label": "Ruijie Networks (RGOS)"},
    {"group": "Other Vendors", "driver": "dell_os10", "label": "Dell EMC SmartFabric OS10"},
    {"group": "Other Vendors", "driver": "dell_force10", "label": "Dell Force10"},
    {"group": "Other Vendors", "driver": "extreme_exos", "label": "Extreme Networks EXOS"},
    {"group": "Other Vendors", "driver": "f5_tmsh", "label": "F5 BIG-IP (TMSH)"},
    {"group": "Other Vendors", "driver": "vyos", "label": "VyOS Router"},
    {"group": "Other Vendors", "driver": "linux", "label": "Linux / Generic SSH Host"},
]

SUPPORTED_DEVICE_TYPES = tuple(item["driver"] for item in VENDOR_CATALOG)

# Compact offline fallback map of common network/endpoint vendor OUIs (24-bit prefixes)
BUILTIN_OUI_FALLBACK: dict[str, str] = {
    # Cisco
    "00000C": "Cisco Systems, Inc",
    "001B54": "Cisco Systems, Inc",
    "2C73A0": "Cisco Systems, Inc",
    "F4CF8D": "Cisco Systems, Inc",
    "00070E": "Cisco Systems, Inc",
    "001AA1": "Cisco Systems, Inc",
    "58BF25": "Cisco Systems, Inc",
    "70105C": "Cisco Systems, Inc",
    "885A92": "Cisco Systems, Inc",
    # Aruba / HPE / Silver Peak / Ruckus
    "001BBC": "Silver Peak / HPE Aruba EdgeConnect",
    "FC7FF1": "Aruba, a Hewlett Packard Enterprise Company",
    "30F65D": "Hewlett Packard Enterprise",
    "001A1E": "Aruba, a Hewlett Packard Enterprise Company",
    "24DE9A": "Aruba, a Hewlett Packard Enterprise Company",
    "D8C7C8": "Aruba, a Hewlett Packard Enterprise Company",
    "9C1C12": "Aruba, a Hewlett Packard Enterprise Company",
    "B45D50": "Aruba, a Hewlett Packard Enterprise Company",
    "3CA82A": "Hewlett Packard Enterprise",
    "50EB1A": "Brocade / Ruckus",
    "C4108A": "Ruckus Wireless",
    "74911A": "Ruckus Wireless",
    # CCTV / IP Cameras
    "04EECD": "Hangzhou Hikvision Digital Technology Co.,Ltd.",
    "C42F90": "Hangzhou Hikvision Digital Technology Co.,Ltd.",
    "4419B6": "Hangzhou Hikvision Digital Technology Co.,Ltd.",
    "B4A382": "Hangzhou Hikvision Digital Technology Co.,Ltd.",
    "4C11BF": "Hangzhou Hikvision Digital Technology Co.,Ltd.",
    "54C415": "Hangzhou Hikvision Digital Technology Co.,Ltd.",
    "BCAD28": "Hangzhou Hikvision Digital Technology Co.,Ltd.",
    "2857BE": "Hangzhou Hikvision Digital Technology Co.,Ltd.",
    "E0508B": "Zhejiang Dahua Technology Co., Ltd.",
    "3CEF8C": "Zhejiang Dahua Technology Co., Ltd.",
    "9002A9": "Zhejiang Dahua Technology Co., Ltd.",
    "00408C": "Axis Communications AB",
    "ACCC8E": "Axis Communications AB",
    "B8A44F": "Axis Communications AB",
    "C47905": "Zhejiang Uniview Technologies",
    "000918": "Hanwha Techwin (Samsung Camera)",
    "E43022": "Hanwha Vision Co., Ltd.",
    # MikroTik / Ubiquiti / TP-Link / D-Link
    "D4CA6D": "Routerboard.com (MikroTik)",
    "48A98A": "Routerboard.com (MikroTik)",
    "64D154": "Routerboard.com (MikroTik)",
    "B869F4": "Routerboard.com (MikroTik)",
    "CC2DE0": "Routerboard.com (MikroTik)",
    "F09FC2": "Ubiquiti Inc",
    "788A20": "Ubiquiti Inc",
    "245A4C": "Ubiquiti Inc",
    "E063DA": "Ubiquiti Inc",
    "802AA8": "Ubiquiti Inc",
    "0019E0": "TP-LINK TECHNOLOGIES",
    "50C7BF": "TP-LINK TECHNOLOGIES",
    "001CF0": "D-Link Corporation",
    # Security / Core Vendors
    "00090F": "Fortinet, Inc.",
    "704CA5": "Fortinet, Inc.",
    "906CAC": "Fortinet, Inc.",
    "001B17": "Palo Alto Networks",
    "00869C": "Palo Alto Networks",
    "000585": "Juniper Networks",
    "2C2172": "Juniper Networks",
    "00E0FC": "Huawei Technologies Co.,Ltd",
    "4846FB": "Huawei Technologies Co.,Ltd",
    "001C73": "Arista Networks",
    "28993A": "Arista Networks",
    "001AD9": "Ruijie Networks Co.,LTD",
    "58696C": "Ruijie Networks Co.,LTD",
    "000496": "Extreme Networks",
    # IP Phones / VoIP
    "001565": "Yealink (Xiamen) Network Technology",
    "805EC0": "Yealink (Xiamen) Network Technology",
    "249AD8": "Yealink (Xiamen) Network Technology",
    "0004F2": "Polycom, Inc.",
    "64167F": "Polycom, Inc.",
    "000B82": "Grandstream Networks, Inc.",
    "C074AD": "Grandstream Networks, Inc.",
    "00040D": "Avaya Inc.",
    # Printers / Scanners
    "0026AB": "Seiko Epson Corporation",
    "64EB8C": "Seiko Epson Corporation",
    "001E8F": "Canon Inc.",
    "180C77": "Canon Inc.",
    "001BA9": "Brother Industries, Ltd.",
    "30055C": "Brother Industries, Ltd.",
    "00074D": "Zebra Technologies",
    "00A0F8": "Zebra Technologies",
    "002673": "Ricoh Company, Ltd.",
    "0017C8": "Kyocera Display / Document Solutions",
    # Servers / NAS / Virtualization
    "005056": "VMware, Inc.",
    "000C29": "VMware, Inc.",
    "001132": "Synology Incorporated",
    "00089B": "QNAP Systems, Inc.",
    "002590": "Super Micro Computer, Inc.",
    "0CC47A": "Super Micro Computer, Inc.",
    # PCs / Laptops / NICs / Motherboards
    "D4BED9": "Dell Inc.",
    "B8AC6F": "Dell Inc.",
    "001EC9": "Dell Inc.",
    "A44CC8": "Dell Inc.",
    "F8BC12": "Dell Inc.",
    "3C970E": "LCFC / Lenovo",
    "54E1AD": "LCFC / Lenovo",
    "C85B76": "LCFC / Lenovo",
    "98FA9B": "LCFC / Lenovo",
    "AC220B": "ASUSTek COMPUTER INC.",
    "3C7C3F": "ASUSTek COMPUTER INC.",
    "50E549": "GIGA-BYTE TECHNOLOGY",
    "B42E99": "GIGA-BYTE TECHNOLOGY",
    "D8BBC1": "Micro-Star INTL (MSI)",
    "00E04C": "Realtek Semiconductor Corp.",
    "E86A64": "Intel Corporate",
    "001B21": "Intel Corporate",
    "A4BB6D": "Intel Corporate",
    "3417EB": "Dell Inc.",
    "DC4A3E": "HP Inc.",
    "1062E5": "HP Inc.",
    "48BA4E": "Hewlett Packard",
    "002655": "Hewlett Packard",
    "70188B": "Acer Inc.",
    "641666": "Nest Labs",
    "3C5AB4": "Google, Inc.",
    "F01898": "Apple, Inc.",
    "A483E7": "Apple, Inc.",
    "DC2B2A": "Apple, Inc.",
}

_LOCK = threading.RLock()
_OUI_DB: dict[int, dict[str, str]] | None = None


def ensure_dirs() -> None:
    for d in (DATA_DIR, BACKUPS_DIR, TOPOLOGIES_DIR, REPORTS_DIR, OUI_CACHE_DIR, LOGS_DIR):
        d.mkdir(parents=True, exist_ok=True)


def _read_json(path: Path, default: Any) -> Any:
    if not path.is_file():
        return default
    try:
        return json_loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def json_loads(text: str) -> Any:
    import json

    return json.loads(text)


def _write_json(path: Path, data: Any) -> None:
    import json

    ensure_dirs()
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def _empty_workspace() -> dict[str, Any]:
    return {
        "version": 2,
        "sites": [],
        "devices": [],
        "vlans": {},
        "links": [],
        "access_points": [],
    }


def _empty_creds() -> dict[str, Any]:
    return {
        "default_id": "",
        "profiles": [],
    }


def _load_ws() -> dict[str, Any]:
    ws = _read_json(WORKSPACE_FILE, None)
    if not isinstance(ws, dict):
        ws = _empty_workspace()
    ws.setdefault("sites", [])
    ws.setdefault("devices", [])
    ws.setdefault("vlans", {})
    ws.setdefault("links", [])
    ws.setdefault("access_points", [])
    return ws


def _save_ws(ws: dict[str, Any]) -> None:
    ws["updated_at"] = datetime.now().isoformat(timespec="seconds")
    _write_json(WORKSPACE_FILE, ws)


def _load_creds() -> dict[str, Any]:
    data = _read_json(CREDENTIALS_FILE, None)
    if not isinstance(data, dict):
        data = _empty_creds()
    data.setdefault("default_id", "")
    data.setdefault("profiles", [])
    return data


def _save_creds(data: dict[str, Any]) -> None:
    _write_json(CREDENTIALS_FILE, data)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def extract_mgmt_ip(ip_field: str) -> str:
    """Return the first valid IPv4 address from a field."""
    ips = re.findall(r"\b(?:\d{1,3}\.){3}\d{1,3}\b", str(ip_field or ""))
    for ip in ips:
        parts = ip.split(".")
        if all(0 <= int(p) <= 255 for p in parts):
            return ip
    return ""


def _infer_device_type(model: str = "", role: str = "", os_ver: str = "", explicit: str = "") -> str:
    exp = (explicit or "").strip().lower()
    if exp in SUPPORTED_DEVICE_TYPES:
        return exp
    blob = f"{model} {role} {os_ver} {exp}".lower()
    if "mikrotik" in blob or "routeros" in blob or "ccr" in blob or "rb4011" in blob or "rb5009" in blob or "rb3011" in blob or "crs" in blob:
        if "swos" in blob or "switchos" in blob or "css" in blob:
            return "mikrotik_switchos"
        return "mikrotik_routeros"
    if "fortinet" in blob or "fortigate" in blob or "fortios" in blob or "fortiswitch" in blob or "fg-" in blob:
        return "fortinet"
    if "palo alto" in blob or "pan-os" in blob or "panos" in blob or re.search(r"\bpa-\d", blob):
        return "paloalto_panos"
    if "check point" in blob or "checkpoint" in blob or "gaia" in blob:
        return "checkpoint_gaia"
    if "sophos" in blob or "sfos" in blob:
        return "sophos_sfos"
    if "aruba" in blob and any(k in blob for k in ("6300", "6200", "6100", "6400", "8325", "aoscx", "aos-cx", "jl6", "fl.10")):
        return "aruba_aoscx"
    if "aruba" in blob and any(k in blob for k in ("wlc", "controller", "mobility", "7005", "7010", "7205", "9004")):
        return "aruba_os"
    if "aruba" in blob and any(k in blob for k in ("2530", "2540", "2930", "aos-switch", "osswitch")):
        return "aruba_osswitch"
    if "comware" in blob or "h3c" in blob or "5130" in blob or "5510" in blob:
        return "hp_comware"
    if "procurve" in blob or "hp " in blob:
        return "hp_procurve"
    if "nexus" in blob or "n9k" in blob or "n3k" in blob or "nx-os" in blob or "nxos" in blob:
        return "cisco_nxos"
    if "ios-xr" in blob or "iosxr" in blob or "asr9" in blob or "ncs" in blob:
        return "cisco_xr"
    if "ftd" in blob or "firepower" in blob or "fpr-" in blob:
        return "cisco_ftd"
    if "asa" in blob:
        return "cisco_asa"
    if any(k in blob for k in ("sg300", "sg350", "cbs250", "cbs350", "s300")):
        return "cisco_s300"
    if "juniper" in blob or "junos" in blob or any(k in blob for k in ("ex2", "ex3", "ex4", "qfx", "srx", "mx")):
        return "juniper_junos"
    if "huawei" in blob or "vrp" in blob or any(k in blob for k in ("s57", "s67", "ce68", "ar1", "ar2", "ar6")):
        return "huawei"
    if "arista" in blob or "eos" in blob or "dcs-" in blob:
        return "arista_eos"
    if "edgerouter" in blob or "edgeos" in blob:
        return "ubiquiti_edgerouter"
    if "edgeswitch" in blob:
        return "ubiquiti_edgeswitch"
    if "unifi" in blob or "usw-" in blob:
        return "ubiquiti_unifiswitch"
    if "ruijie" in blob or "rgos" in blob or "reyee" in blob:
        return "ruijie_os"
    if "os10" in blob:
        return "dell_os10"
    if "force10" in blob or "ftos" in blob:
        return "dell_force10"
    if "extreme" in blob or "exos" in blob:
        return "extreme_exos"
    if "f5" in blob or "big-ip" in blob or "bigip" in blob or "tmsh" in blob:
        return "f5_tmsh"
    if "vyos" in blob:
        return "vyos"
    if "linux" in blob or "ubuntu" in blob or "debian" in blob or "centos" in blob or "rocky" in blob:
        return "linux"
    return "cisco_ios"


def _infer_ssh_supported(role: str, model: str) -> bool:
    blob = f"{role} {model}".lower()
    if any(k in blob for k in ("sd-wan", "edgeconnect", "unmanaged", "non-ssh", "instant on", "cctv", "nvr", "modem", "isp")):
        return False
    return True


def _infer_icon_type(role: str, model: str, hostname: str) -> str:
    blob = f"{role} {model} {hostname}".lower()
    if any(k in blob for k in ("cloud", "mpls", "internet")):
        return "cloud-wan"
    if any(k in blob for k in ("modem", "ont", "isp")):
        return "isp-modem"
    if any(k in blob for k in ("load balancer", "loadbalancer", "f5", "big-ip", "adc", "lb-")):
        return "loadbalancer-box"
    if "vpn" in blob and "firewall" not in blob:
        return "vpn-gw"
    if any(k in blob for k in ("firewall", "fortigate", "palo alto", "pan-os", "asa", "ftd", "srx", "checkpoint", "check point", "sophos", "fw-")):
        return "firewall-box"
    if "sd-wan" in blob or "edgeconnect" in blob or "silver peak" in blob:
        return "sdwan-box"
    if "wlc" in blob or "wireless controller" in blob:
        return "wlc-box"
    if any(k in blob for k in ("mikrotik", "router", "ccr", "rb4", "rb5", "isr", "asr", "vyos", "edgerouter", "mx2", "mx4")):
        return "router-box"
    if "core" in blob or "l3" in blob or "6300" in blob or "3850" in blob or "9300" in blob:
        return "sw-core"
    if "instant on" in blob or "1930" in blob:
        return "sw-instanton"
    if "cctv" in blob or "nvr" in blob:
        return "sw-cctv"
    if "server" in blob and ("switch" not in blob and "accs" not in blob and "ws-c" not in blob):
        return "server-box"
    if "ap-" in blob or "access point" in blob:
        return "aruba-ap"
    return "sw-l2"


def _slugify_site_code(name: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9]+", "-", (name or "").strip().upper()).strip("-")
    return cleaned[:16] or "SITE-1"


def _safe_folder_name(name: str) -> str:
    cleaned = re.sub(r'[\\/*?:"<>|\s]+', "_", (name or "Other").strip())
    return cleaned.strip("_") or "Other"


# ---------------------------------------------------------------------------
# Public Workspace Snapshot (Safe — NEVER returns plaintext credentials)
# ---------------------------------------------------------------------------
def list_credentials_safe() -> dict[str, Any]:
    with _LOCK:
        creds = _load_creds()
        profiles = []
        for p in creds["profiles"]:
            profiles.append(
                {
                    "id": p.get("id", ""),
                    "name": p.get("name", ""),
                    "username": p.get("username", ""),
                    "has_password": bool(p.get("password")),
                    "has_secret": bool(p.get("secret")),
                    "device_type_default": p.get("device_type_default", "cisco_ios"),
                    "port": int(p.get("port") or 22),
                    "description": p.get("description", ""),
                    "is_default": p.get("id") == creds.get("default_id"),
                }
            )
        return {
            "default_id": creds.get("default_id", ""),
            "profiles": profiles,
        }


def get_workspace_snapshot() -> dict[str, Any]:
    with _LOCK:
        ws = _load_ws()
        creds_safe = list_credentials_safe()
        site_map = {s["code"]: s for s in ws["sites"]}
        devices = []
        for d in ws["devices"]:
            sc = d.get("site_code", "")
            sm = site_map.get(sc, {})
            devices.append(
                {
                    **d,
                    "site_name": d.get("site_name") or sm.get("name", sc),
                }
            )
        return {
            "sites": ws["sites"],
            "devices": devices,
            # Keep alias key "switches" for convenience in older callers/UI helpers
            "switches": devices,
            "vlans": ws["vlans"],
            "links": ws["links"],
            "port_mappings": ws["links"],
            "access_points": ws.get("access_points", []),
            "credentials": creds_safe,
            "supported_device_types": list(SUPPORTED_DEVICE_TYPES),
            "vendor_catalog": VENDOR_CATALOG,
            "stats": {
                "site_count": len(ws["sites"]),
                "device_count": len(devices),
                "ssh_device_count": sum(1 for d in devices if d.get("ssh_supported", True)),
                "vlan_count": sum(len(v) for v in ws["vlans"].values()),
                "link_count": len(ws["links"]),
                "credential_count": len(creds_safe["profiles"]),
            },
            "updated_at": ws.get("updated_at", ""),
        }


# ---------------------------------------------------------------------------
# Credential Profiles CRUD & Resolution
# ---------------------------------------------------------------------------
def upsert_credential(payload: dict[str, Any]) -> dict[str, Any]:
    with _LOCK:
        creds = _load_creds()
        cid = (payload.get("id") or "").strip()
        name = (payload.get("name") or "").strip()
        username = (payload.get("username") or "").strip()
        password = payload.get("password")
        secret = payload.get("secret")
        dev_type = _infer_device_type(explicit=payload.get("device_type_default") or "cisco_ios")
        port = int(payload.get("port") or 22)
        description = (payload.get("description") or "").strip()
        make_default = bool(payload.get("is_default"))

        if not name:
            raise ValueError("Credential profile name is required.")
        if not username:
            raise ValueError("Username is required.")

        existing = None
        if cid:
            existing = next((p for p in creds["profiles"] if p["id"] == cid), None)
        if existing is None and not cid:
            existing = next(
                (p for p in creds["profiles"] if p["name"].lower() == name.lower()), None
            )

        if existing:
            existing["name"] = name
            existing["username"] = username
            if password not in (None, ""):
                existing["password"] = str(password)
            if secret not in (None, ""):
                existing["secret"] = str(secret)
            elif not existing.get("secret") and existing.get("password"):
                existing["secret"] = existing["password"]
            existing["device_type_default"] = dev_type
            existing["port"] = port
            existing["description"] = description
            cid = existing["id"]
        else:
            if not password:
                raise ValueError("Password is required when creating a new credential profile.")
            cid = cid or f"cred_{uuid.uuid4().hex[:8]}"
            creds["profiles"].append(
                {
                    "id": cid,
                    "name": name,
                    "username": username,
                    "password": str(password),
                    "secret": str(secret if secret not in (None, "") else password),
                    "device_type_default": dev_type,
                    "port": port,
                    "description": description,
                }
            )

        if make_default or not creds.get("default_id"):
            creds["default_id"] = cid
        _save_creds(creds)
        return list_credentials_safe()


def delete_credential(cred_id: str) -> dict[str, Any]:
    cid = (cred_id or "").strip()
    if not cid:
        raise ValueError("Credential id is required.")
    with _LOCK:
        creds = _load_creds()
        before = len(creds["profiles"])
        creds["profiles"] = [p for p in creds["profiles"] if p["id"] != cid]
        if len(creds["profiles"]) == before:
            raise ValueError(f"Credential profile not found: {cid}")
        if creds.get("default_id") == cid:
            creds["default_id"] = creds["profiles"][0]["id"] if creds["profiles"] else ""
        _save_creds(creds)

        # Detach from sites/devices referencing this profile
        ws = _load_ws()
        changed = False
        for s in ws["sites"]:
            if s.get("cred_id") == cid:
                s["cred_id"] = ""
                changed = True
        for d in ws["devices"]:
            if d.get("cred_id") == cid:
                d["cred_id"] = ""
                changed = True
        if changed:
            _save_ws(ws)

        return list_credentials_safe()


def _find_or_create_cred_profile(username: str, password: str, secret: str = "", label: str = "") -> str:
    """Reuse an existing credential profile matching username/password or create one."""
    user = (username or "").strip()
    pw = str(password or "")
    sec = str(secret or pw)
    if not user or not pw:
        return ""
    with _LOCK:
        creds = _load_creds()
        for p in creds["profiles"]:
            if p.get("username") == user and p.get("password") == pw:
                return p["id"]
        cid = f"cred_{uuid.uuid4().hex[:8]}"
        pname = (label or f"Imported ({user})").strip()
        # Ensure unique profile name
        existing_names = {p["name"].lower() for p in creds["profiles"]}
        if pname.lower() in existing_names:
            pname = f"{pname} #{len(creds['profiles']) + 1}"
        creds["profiles"].append(
            {
                "id": cid,
                "name": pname,
                "username": user,
                "password": pw,
                "secret": sec,
                "device_type_default": "cisco_ios",
                "port": 22,
                "description": "Auto-created during batch import",
            }
        )
        if not creds.get("default_id"):
            creds["default_id"] = cid
        _save_creds(creds)
        return cid


def resolve_device_creds(
    ip_or_device: str | dict[str, Any],
    override_creds: dict[str, Any] | None = None,
    profile_id: str | None = None,
) -> tuple[str, str, str, int]:
    """Resolve (username, password, secret, port) with strict priority order.

    Priority:
      1. override_creds (inline username + password in request)
      2. explicit profile_id in request
      3. device.cred_id
      4. site.cred_id
      5. default credential profile
    """
    ov = override_creds or {}
    if (ov.get("username") or "").strip() and ov.get("password"):
        user = str(ov["username"]).strip()
        pw = str(ov["password"])
        sec = str(ov.get("secret") or pw)
        port = int(ov.get("port") or 22)
        return user, pw, sec, port

    with _LOCK:
        creds = _load_creds()
        prof_map = {p["id"]: p for p in creds["profiles"]}

        dev: dict[str, Any] | None = None
        if isinstance(ip_or_device, dict):
            dev = ip_or_device
        else:
            dev = get_device_by_ip(ip_or_device)

        site_cred_id = ""
        if dev and dev.get("site_code"):
            ws = _load_ws()
            site = next((s for s in ws["sites"] if s["code"] == dev["site_code"]), None)
            if site:
                site_cred_id = site.get("cred_id", "")

        candidates = [
            (profile_id or "").strip(),
            (ov.get("profile_id") or "").strip(),
            (dev.get("cred_id") or "").strip() if dev else "",
            site_cred_id,
            creds.get("default_id", ""),
        ]
        for cid in candidates:
            if cid and cid in prof_map:
                p = prof_map[cid]
                user = (p.get("username") or "").strip()
                pw = str(p.get("password") or "")
                if user and pw:
                    sec = str(p.get("secret") or pw)
                    port = int(p.get("port") or 22)
                    return user, pw, sec, port

        # Optional env var fallback for headless automation
        env_u = os.environ.get("NETOPS_SSH_USER", "").strip()
        env_p = os.environ.get("NETOPS_SSH_PASS", "")
        if env_u and env_p:
            return env_u, env_p, os.environ.get("NETOPS_SSH_SECRET", env_p), 22

    raise ValueError(
        "No SSH credentials configured for this device. "
        "Add a Credential Profile in 'Devices, Batch & Credentials' or enter inline credentials."
    )


def get_device_type(ip_or_device: str | dict[str, Any], override_type: str | None = None) -> str:
    if override_type and override_type.strip().lower() in SUPPORTED_DEVICE_TYPES:
        return override_type.strip().lower()
    dev = ip_or_device if isinstance(ip_or_device, dict) else get_device_by_ip(ip_or_device)
    if dev and dev.get("device_type") in SUPPORTED_DEVICE_TYPES:
        return dev["device_type"]
    if dev:
        return _infer_device_type(dev.get("model", ""), dev.get("role", ""), dev.get("ios", ""))
    return "cisco_ios"


# ---------------------------------------------------------------------------
# Sites CRUD
# ---------------------------------------------------------------------------
def get_site_meta(site_code: str) -> dict[str, Any]:
    with _LOCK:
        ws = _load_ws()
        for s in ws["sites"]:
            if s["code"].upper() == (site_code or "").upper():
                return s
    return {
        "code": site_code or "OTHER",
        "name": site_code or "Other",
        "folder": _safe_folder_name(site_code or "Other"),
        "gw": "",
        "tz": "",
        "cred_id": "",
    }


def upsert_site(payload: dict[str, Any]) -> dict[str, Any]:
    with _LOCK:
        ws = _load_ws()
        code = (payload.get("code") or "").strip().upper()
        name = (payload.get("name") or code).strip()
        if not code:
            if name:
                code = _slugify_site_code(name)
            else:
                raise ValueError("Site code or name is required.")
        folder = _safe_folder_name(payload.get("folder") or name)
        gw = (payload.get("gw") or "").strip()
        tz = (payload.get("tz") or "").strip()
        cred_id = (payload.get("cred_id") or "").strip()

        existing = next((s for s in ws["sites"] if s["code"].upper() == code), None)
        if existing:
            existing.update({"code": code, "name": name, "folder": folder, "gw": gw, "tz": tz, "cred_id": cred_id})
        else:
            ws["sites"].append({"code": code, "name": name, "folder": folder, "gw": gw, "tz": tz, "cred_id": cred_id})
        ws["vlans"].setdefault(code, [])
        _save_ws(ws)
        return get_workspace_snapshot()


def delete_site(site_code: str) -> dict[str, Any]:
    code = (site_code or "").strip().upper()
    if not code:
        raise ValueError("Site code is required.")
    with _LOCK:
        ws = _load_ws()
        ws["sites"] = [s for s in ws["sites"] if s["code"].upper() != code]
        ws["devices"] = [d for d in ws["devices"] if d.get("site_code", "").upper() != code]
        ws["vlans"].pop(code, None)
        ws["links"] = [l for l in ws["links"] if l.get("site_code", "").upper() != code]
        _save_ws(ws)
        return get_workspace_snapshot()


# ---------------------------------------------------------------------------
# Devices CRUD
# ---------------------------------------------------------------------------
def get_device_by_ip(ip: str) -> dict[str, Any] | None:
    target = (ip or "").strip()
    if not target:
        return None
    with _LOCK:
        ws = _load_ws()
        for d in ws["devices"]:
            if d.get("ip") == target:
                return dict(d)
    return None


def get_device_by_hostname(hostname: str) -> dict[str, Any] | None:
    hl = (hostname or "").strip().lower()
    if not hl:
        return None
    with _LOCK:
        ws = _load_ws()
        for d in ws["devices"]:
            if (d.get("hostname") or "").lower() == hl:
                return dict(d)
        norm_hl = re.sub(r"[^a-z0-9]", "", hl.replace("accs", "acc"))
        for d in ws["devices"]:
            norm_sw = re.sub(r"[^a-z0-9]", "", (d.get("hostname") or "").lower().replace("accs", "acc"))
            if norm_sw and norm_sw == norm_hl:
                return dict(d)
    return None


def upsert_device(payload: dict[str, Any]) -> dict[str, Any]:
    with _LOCK:
        ws = _load_ws()
        ip = extract_mgmt_ip(payload.get("ip") or "")
        if not ip:
            raise ValueError("A valid IPv4 address is required.")
        hostname = (payload.get("hostname") or ip).strip()
        site_code = (payload.get("site_code") or "DEFAULT").strip().upper()
        site_name = (payload.get("site_name") or "").strip()
        role = (payload.get("role") or "Access / Dist (L2)").strip()
        model = (payload.get("model") or "").strip()
        sn = (payload.get("sn") or "").strip()
        ios = (payload.get("ios") or "").strip()
        mac = (payload.get("mac") or "").strip()
        remarks = (payload.get("remarks") or "").strip()
        cred_id = (payload.get("cred_id") or "").strip()
        dev_type = _infer_device_type(model, role, ios, payload.get("device_type") or "")
        ssh_supported = payload.get("ssh_supported")
        if ssh_supported is None:
            ssh_supported = _infer_ssh_supported(role, model)
        else:
            ssh_supported = bool(ssh_supported)

        # Ensure site exists
        if not any(s["code"].upper() == site_code for s in ws["sites"]):
            ws["sites"].append(
                {
                    "code": site_code,
                    "name": site_name or site_code,
                    "folder": _safe_folder_name(site_name or site_code),
                    "gw": "",
                    "tz": "",
                    "cred_id": "",
                }
            )
            ws["vlans"].setdefault(site_code, [])

        # If inline username/password given while adding device, create/reuse profile
        if not cred_id and payload.get("username") and payload.get("password"):
            cred_id = _find_or_create_cred_profile(
                payload["username"],
                payload["password"],
                payload.get("secret", ""),
                label=f"{hostname}",
            )

        rec = {
            "id": (payload.get("id") or f"dev_{ip.replace('.', '_')}").strip(),
            "site_code": site_code,
            "role": role,
            "hostname": hostname,
            "ip": ip,
            "ip_raw": str(payload.get("ip_raw") or payload.get("ip") or ip).strip(),
            "model": model,
            "sn": sn,
            "ios": ios,
            "mac": mac,
            "remarks": remarks,
            "device_type": dev_type,
            "cred_id": cred_id,
            "is_core": "core" in role.lower(),
            "is_sdwan": "sd-wan" in role.lower() or "edgeconnect" in model.lower(),
            "is_cisco": "ws-c" in model.lower() or "c2960" in model.lower() or "c3850" in model.lower() or dev_type == "cisco_ios",
            "ssh_supported": ssh_supported,
            "icon": payload.get("icon") or _infer_icon_type(role, model, hostname),
        }

        idx = next((i for i, d in enumerate(ws["devices"]) if d.get("ip") == ip), None)
        if idx is not None:
            if not cred_id and ws["devices"][idx].get("cred_id"):
                rec["cred_id"] = ws["devices"][idx]["cred_id"]
            ws["devices"][idx] = rec
        else:
            ws["devices"].append(rec)

        _save_ws(ws)
        return get_workspace_snapshot()


def delete_device(ip_or_id: str) -> dict[str, Any]:
    key = (ip_or_id or "").strip()
    if not key:
        raise ValueError("Device IP or id is required.")
    with _LOCK:
        ws = _load_ws()
        ws["devices"] = [
            d for d in ws["devices"] if d.get("ip") != key and d.get("id") != key
        ]
        _save_ws(ws)
        return get_workspace_snapshot()


def enrich_device_metadata(
    ip: str,
    model: str = "",
    ios: str = "",
    sn: str = "",
    hostname: str = "",
) -> None:
    """Persist discovered hardware metadata into workspace.json for empty fields."""
    target = (ip or "").strip()
    if not target:
        return
    with _LOCK:
        ws = _load_ws()
        dev = next((d for d in ws["devices"] if d.get("ip") == target), None)
        if not dev:
            return
        changed = False
        if model and not dev.get("model"):
            dev["model"] = model.strip()
            changed = True
        if ios and not dev.get("ios"):
            dev["ios"] = ios.strip()
            changed = True
        if sn and not dev.get("sn"):
            dev["sn"] = sn.strip()
            changed = True
        if hostname and (not dev.get("hostname") or dev.get("hostname") == target):
            dev["hostname"] = hostname.strip()
            changed = True
        if changed:
            _save_ws(ws)


# ---------------------------------------------------------------------------
# VLANs & Links CRUD
# ---------------------------------------------------------------------------
def upsert_vlan(payload: dict[str, Any]) -> dict[str, Any]:
    with _LOCK:
        ws = _load_ws()
        site_code = (payload.get("site_code") or "").strip().upper()
        if not site_code:
            raise ValueError("Site code is required.")
        try:
            vid = int(payload.get("vlan_id"))
        except Exception:
            raise ValueError("Valid numeric VLAN ID is required.")
        if not (1 <= vid <= 4094):
            raise ValueError("VLAN ID must be between 1 and 4094.")

        vlist = ws["vlans"].setdefault(site_code, [])
        rec = {
            "vlan_id": vid,
            "name": (payload.get("name") or f"VLAN{vid}").strip(),
            "cidr": (payload.get("cidr") or "").strip(),
            "mask": (payload.get("mask") or "").strip(),
            "gateway": (payload.get("gateway") or "").strip(),
            "usable_range": (payload.get("usable_range") or "").strip(),
            "status": (payload.get("status") or "up").strip(),
            "remarks": (payload.get("remarks") or "").strip(),
        }
        idx = next((i for i, v in enumerate(vlist) if int(v["vlan_id"]) == vid), None)
        if idx is not None:
            vlist[idx] = rec
        else:
            vlist.append(rec)
        vlist.sort(key=lambda x: int(x["vlan_id"]))

        if not any(s["code"].upper() == site_code for s in ws["sites"]):
            ws["sites"].append(
                {
                    "code": site_code,
                    "name": site_code,
                    "folder": _safe_folder_name(site_code),
                    "gw": "",
                    "tz": "",
                    "cred_id": "",
                }
            )

        _save_ws(ws)
        return get_workspace_snapshot()


def delete_vlan(site_code: str, vlan_id: int) -> dict[str, Any]:
    sc = (site_code or "").strip().upper()
    with _LOCK:
        ws = _load_ws()
        if sc in ws["vlans"]:
            ws["vlans"][sc] = [v for v in ws["vlans"][sc] if int(v["vlan_id"]) != int(vlan_id)]
            _save_ws(ws)
        return get_workspace_snapshot()


def add_link(payload: dict[str, Any]) -> dict[str, Any]:
    with _LOCK:
        ws = _load_ws()
        rec = {
            "site_code": (payload.get("site_code") or "").strip().upper(),
            "category": (payload.get("category") or "Switch Uplink").strip(),
            "device_a": (payload.get("device_a") or "").strip(),
            "port_a": (payload.get("port_a") or "").strip(),
            "device_b": (payload.get("device_b") or "").strip(),
            "port_b": (payload.get("port_b") or "").strip(),
            "media": (payload.get("media") or "").strip(),
            "description": (payload.get("description") or "").strip(),
        }
        if not rec["device_a"] or not rec["device_b"]:
            raise ValueError("Both device_a and device_b are required.")
        ws["links"].append(rec)
        _save_ws(ws)
        return get_workspace_snapshot()


# ---------------------------------------------------------------------------
# Batch Import (CSV, XLSX flat or multi-sheet docs, TXT, Bulk Paste)
# ---------------------------------------------------------------------------
HEADER_ALIASES = {
    "ip": {"ip", "ipaddress", "mgmtip", "managementip", "host", "address", "ipaddr"},
    "hostname": {"hostname", "name", "device", "devicename", "switch", "switchname", "sysname"},
    "site_code": {"site", "sitecode", "locationcode", "branchcode"},
    "site_name": {"sitename", "location", "branch"},
    "role": {"role", "type", "category", "devicerole", "layer"},
    "model": {"model", "platform", "hardware", "pid", "sku"},
    "sn": {"sn", "serial", "serialnumber", "serialno"},
    "ios": {"ios", "os", "osversion", "osiosversion", "version", "firmware"},
    "mac": {"mac", "basemac", "macaddress"},
    "device_type": {"devicetype", "vendor", "driver", "netmikotype", "nos"},
    "remarks": {"remarks", "notes", "note", "description", "comment", "comments"},
    "username": {"username", "user", "sshuser"},
    "password": {"password", "pass", "sshpass", "pwd"},
    "secret": {"secret", "enablesecret", "enablepassword", "enable"},
    "cred_profile": {"credprofile", "credential", "credentialprofile", "cred", "profile"},
}

VLAN_HEADER_ALIASES = {
    "site_code": {"site", "sitecode"},
    "vlan_id": {"vlan", "vlanid", "vid", "id"},
    "name": {"name", "vlanname", "description", "label"},
    "cidr": {"cidr", "subnet", "network", "prefix"},
    "mask": {"mask", "netmask", "subnetmask"},
    "gateway": {"gateway", "gw", "svi", "defaultgateway"},
    "usable_range": {"usablerange", "range", "dhcprange", "iprange"},
    "status": {"status", "state"},
    "remarks": {"remarks", "notes", "note", "comment", "keterangan"},
}


def _norm_header(h: Any) -> str:
    return re.sub(r"[^a-z0-9]", "", str(h or "").lower())


def _map_headers(headers: list[Any], aliases: dict[str, set[str]]) -> dict[str, int]:
    mapping: dict[str, int] = {}
    for idx, h in enumerate(headers):
        nh = _norm_header(h)
        if not nh:
            continue
        for key, alias_set in aliases.items():
            if key not in mapping and nh in alias_set:
                mapping[key] = idx
                break
    return mapping


def _get_cell(row: list[Any], mapping: dict[str, int], key: str) -> str:
    idx = mapping.get(key)
    if idx is None or idx >= len(row):
        return ""
    val = row[idx]
    return str(val).strip() if val is not None else ""


def _parse_bulk_text_lines(text: str) -> list[dict[str, str]]:
    """Parse flexible TXT/paste lines:
    Supports CSV/TSV with optional header, OR simple lines:
      ip
      ip,hostname
      ip hostname site_code device_type username password
    """
    raw_lines = [l.strip() for l in (text or "").splitlines() if l.strip() and not l.strip().startswith("#")]
    if not raw_lines:
        return []

    first = raw_lines[0]
    delim = "\t" if "\t" in first else (";" if ";" in first else ",")
    if delim in first:
        reader = csv.reader(io.StringIO("\n".join(raw_lines)), delimiter=delim)
        rows = list(reader)
        if rows:
            hmap = _map_headers(rows[0], HEADER_ALIASES)
            if "ip" in hmap:
                out = []
                for r in rows[1:]:
                    if not any(str(c).strip() for c in r):
                        continue
                    out.append({k: _get_cell(r, hmap, k) for k in HEADER_ALIASES})
                return out

    # Headerless lines
    parsed = []
    for line in raw_lines:
        if delim in line:
            parts = [p.strip() for p in line.split(delim)]
        else:
            parts = line.split()
        if not parts:
            continue
        # Detect if first token is IP or hostname
        ip = extract_mgmt_ip(parts[0])
        if ip:
            rec = {
                "ip": parts[0],
                "hostname": parts[1] if len(parts) > 1 else "",
                "site_code": parts[2] if len(parts) > 2 else "",
                "device_type": parts[3] if len(parts) > 3 else "",
                "username": parts[4] if len(parts) > 4 else "",
                "password": parts[5] if len(parts) > 5 else "",
                "secret": parts[6] if len(parts) > 6 else "",
            }
        elif len(parts) > 1 and extract_mgmt_ip(parts[1]):
            rec = {
                "hostname": parts[0],
                "ip": parts[1],
                "site_code": parts[2] if len(parts) > 2 else "",
                "device_type": parts[3] if len(parts) > 3 else "",
                "username": parts[4] if len(parts) > 4 else "",
                "password": parts[5] if len(parts) > 5 else "",
                "secret": parts[6] if len(parts) > 6 else "",
            }
        else:
            continue
        parsed.append(rec)
    return parsed


def _parse_site_names_from_workbook(wb: openpyxl.Workbook) -> dict[str, str]:
    """Read per-site sheet titles like 'Makassar (MKS-01)' -> {'MKS-01': 'Makassar'}."""
    found: dict[str, str] = {}
    for sname in wb.sheetnames:
        ws = wb[sname]
        a1 = str(ws.cell(1, 1).value or "").strip()
        m = re.match(r"^(.+?)\s*\(([A-Za-z0-9_-]{3,20})\)\s*$", a1)
        if m:
            found[m.group(2).strip().upper()] = m.group(1).strip()
    return found


def import_devices_batch(
    content_bytes: bytes | None = None,
    filename: str = "",
    text_content: str = "",
    default_site: str = "DEFAULT",
    default_cred_id: str = "",
    default_device_type: str = "cisco_ios",
    mode: str = "merge",
) -> dict[str, Any]:
    """Import devices (and optionally sites, VLANs, links, APs) from CSV/XLSX/TXT/paste."""
    ext = Path(filename).suffix.lower() if filename else ""
    device_rows: list[dict[str, str]] = []
    vlan_rows: list[dict[str, str]] = []
    link_rows: list[dict[str, str]] = []
    ap_rows: list[dict[str, Any]] = []
    discovered_site_names: dict[str, str] = {}
    is_doc_workbook = False

    if content_bytes and ext == ".xlsx":
        wb = openpyxl.load_workbook(io.BytesIO(content_bytes), data_only=True)
        discovered_site_names = _parse_site_names_from_workbook(wb)

        if "Device_Inventory" in wb.sheetnames:
            is_doc_workbook = True
            ws = wb["Device_Inventory"]
            headers = [ws.cell(1, c).value for c in range(1, ws.max_column + 1)]
            hmap = _map_headers(headers, HEADER_ALIASES)
            for r in range(2, ws.max_row + 1):
                row_vals = [ws.cell(r, c).value for c in range(1, ws.max_column + 1)]
                if not any(v is not None and str(v).strip() for v in row_vals):
                    continue
                device_rows.append({k: _get_cell(row_vals, hmap, k) for k in HEADER_ALIASES})

            if "VLAN_IP_Subnet" in wb.sheetnames:
                wsv = wb["VLAN_IP_Subnet"]
                vheaders = [wsv.cell(1, c).value for c in range(1, wsv.max_column + 1)]
                vmap = _map_headers(vheaders, VLAN_HEADER_ALIASES)
                for r in range(2, wsv.max_row + 1):
                    rvals = [wsv.cell(r, c).value for c in range(1, wsv.max_column + 1)]
                    if not any(v is not None and str(v).strip() for v in rvals):
                        continue
                    vlan_rows.append({k: _get_cell(rvals, vmap, k) for k in VLAN_HEADER_ALIASES})

            if "Port_Mapping" in wb.sheetnames:
                wsp = wb["Port_Mapping"]
                for r in range(2, wsp.max_row + 1):
                    sc = str(wsp.cell(r, 1).value or "").strip().upper()
                    dev_a = str(wsp.cell(r, 3).value or "").strip()
                    dev_b = str(wsp.cell(r, 5).value or "").strip()
                    if not sc or not dev_a or not dev_b:
                        continue
                    link_rows.append(
                        {
                            "site_code": sc,
                            "category": str(wsp.cell(r, 2).value or "Switch Uplink").strip(),
                            "device_a": dev_a,
                            "port_a": str(wsp.cell(r, 4).value or "").strip(),
                            "device_b": dev_b,
                            "port_b": str(wsp.cell(r, 6).value or "").strip(),
                            "media": str(wsp.cell(r, 7).value or "").strip(),
                            "description": str(wsp.cell(r, 8).value or "").strip(),
                        }
                    )

            if "Access_Points" in wb.sheetnames:
                wsa = wb["Access_Points"]
                for r in range(2, wsa.max_row + 1):
                    sc = str(wsa.cell(r, 1).value or "").strip().upper()
                    ap_name = str(wsa.cell(r, 2).value or "").strip()
                    if not sc or not ap_name:
                        continue
                    ap_rows.append(
                        {
                            "site_code": sc,
                            "name": ap_name,
                            "model": str(wsa.cell(r, 3).value or "").strip(),
                            "cluster": str(wsa.cell(r, 4).value or "").strip(),
                            "role": str(wsa.cell(r, 5).value or "").strip(),
                            "ip": str(wsa.cell(r, 6).value or "").strip(),
                            "mac": str(wsa.cell(r, 7).value or "").strip(),
                            "switch": str(wsa.cell(r, 8).value or "").strip(),
                            "port": str(wsa.cell(r, 9).value or "").strip(),
                            "speed": str(wsa.cell(r, 10).value or "").strip(),
                            "poe": str(wsa.cell(r, 11).value or "").strip(),
                            "status": str(wsa.cell(r, 12).value or "Online").strip(),
                        }
                    )
        else:
            ws = wb.active
            headers = [ws.cell(1, c).value for c in range(1, ws.max_column + 1)]
            hmap = _map_headers(headers, HEADER_ALIASES)
            if "ip" not in hmap:
                raise ValueError("Excel file must have an 'ip' (or 'Management IP') column header in row 1.")
            for r in range(2, ws.max_row + 1):
                rvals = [ws.cell(r, c).value for c in range(1, ws.max_column + 1)]
                if not any(v is not None and str(v).strip() for v in rvals):
                    continue
                device_rows.append({k: _get_cell(rvals, hmap, k) for k in HEADER_ALIASES})
    elif content_bytes:
        text = content_bytes.decode("utf-8-sig", errors="ignore")
        device_rows = _parse_bulk_text_lines(text)
    elif text_content:
        device_rows = _parse_bulk_text_lines(text_content)
    else:
        raise ValueError("Provide a CSV/XLSX/TXT file or bulk paste text.")

    with _LOCK:
        ws = _load_ws()
        creds = _load_creds()
        prof_by_name = {p["name"].lower(): p["id"] for p in creds["profiles"]}

        if mode == "replace":
            ws = _empty_workspace()

        site_idx = {s["code"].upper(): s for s in ws["sites"]}
        dev_idx = {d["ip"]: i for i, d in enumerate(ws["devices"])}

        added = 0
        updated = 0
        skipped = 0
        creds_created = 0
        vlans_imported = 0
        links_imported = 0
        errors: list[str] = []

        for sc, sname in discovered_site_names.items():
            if sc not in site_idx:
                site_obj = {
                    "code": sc,
                    "name": sname,
                    "folder": _safe_folder_name(sname),
                    "gw": "",
                    "tz": "",
                    "cred_id": default_cred_id,
                }
                ws["sites"].append(site_obj)
                site_idx[sc] = site_obj
                ws["vlans"].setdefault(sc, [])
            elif site_idx[sc].get("name") == sc and sname:
                site_idx[sc]["name"] = sname
                site_idx[sc]["folder"] = _safe_folder_name(sname)

        for idx_row, row in enumerate(device_rows, start=1):
            ip_raw = row.get("ip", "")
            ip = extract_mgmt_ip(ip_raw)
            if not ip:
                skipped += 1
                if ip_raw:
                    errors.append(f"Row {idx_row}: invalid IP '{ip_raw}'")
                continue
            sc = (row.get("site_code") or default_site or "DEFAULT").strip().upper()
            sname = (row.get("site_name") or discovered_site_names.get(sc) or sc).strip()
            if sc not in site_idx:
                site_obj = {
                    "code": sc,
                    "name": sname,
                    "folder": _safe_folder_name(sname),
                    "gw": "",
                    "tz": "",
                    "cred_id": default_cred_id,
                }
                ws["sites"].append(site_obj)
                site_idx[sc] = site_obj
                ws["vlans"].setdefault(sc, [])

            role = row.get("role") or "Access / Dist (L2)"
            model = row.get("model") or ""
            ios = row.get("ios") or ""
            hostname = row.get("hostname") or ip
            dev_type = _infer_device_type(model, role, ios, row.get("device_type") or default_device_type)
            ssh_supported = _infer_ssh_supported(role, model)

            cred_id = default_cred_id
            cp_name = (row.get("cred_profile") or "").strip()
            if cp_name and cp_name.lower() in prof_by_name:
                cred_id = prof_by_name[cp_name.lower()]
            elif row.get("username") and row.get("password"):
                before_cnt = len(_load_creds()["profiles"])
                cred_id = _find_or_create_cred_profile(
                    row["username"], row["password"], row.get("secret", ""), label=cp_name or f"Batch ({row['username']})"
                )
                after_creds = _load_creds()
                prof_by_name = {p["name"].lower(): p["id"] for p in after_creds["profiles"]}
                if len(after_creds["profiles"]) > before_cnt:
                    creds_created += 1

            rec = {
                "id": f"dev_{ip.replace('.', '_')}",
                "site_code": sc,
                "role": role,
                "hostname": hostname,
                "ip": ip,
                "ip_raw": ip_raw or ip,
                "model": model,
                "sn": row.get("sn") or "",
                "ios": ios,
                "mac": row.get("mac") or "",
                "remarks": row.get("remarks") or "",
                "device_type": dev_type,
                "cred_id": cred_id,
                "is_core": "core" in role.lower(),
                "is_sdwan": "sd-wan" in role.lower() or "edgeconnect" in model.lower(),
                "is_cisco": "ws-c" in model.lower() or "c2960" in model.lower() or "c3850" in model.lower() or dev_type == "cisco_ios",
                "ssh_supported": ssh_supported,
                "icon": _infer_icon_type(role, model, hostname),
            }

            if ip in dev_idx:
                existing_d = ws["devices"][dev_idx[ip]]
                if not rec["cred_id"] and existing_d.get("cred_id"):
                    rec["cred_id"] = existing_d["cred_id"]
                ws["devices"][dev_idx[ip]] = rec
                updated += 1
            else:
                dev_idx[ip] = len(ws["devices"])
                ws["devices"].append(rec)
                added += 1

        # Import VLANs if present in multi-sheet workbook
        if vlan_rows:
            for vr in vlan_rows:
                sc = (vr.get("site_code") or default_site or "DEFAULT").strip().upper()
                vid_m = re.search(r"(\d+)", vr.get("vlan_id", ""))
                if not vid_m:
                    continue
                vid = int(vid_m.group(1))
                vlist = ws["vlans"].setdefault(sc, [])
                vrec = {
                    "vlan_id": vid,
                    "name": vr.get("name") or f"VLAN{vid}",
                    "cidr": vr.get("cidr") or "",
                    "mask": vr.get("mask") or "",
                    "gateway": vr.get("gateway") or "",
                    "usable_range": vr.get("usable_range") or "",
                    "status": vr.get("status") or "up",
                    "remarks": vr.get("remarks") or "",
                }
                existing_i = next((i for i, v in enumerate(vlist) if int(v["vlan_id"]) == vid), None)
                if existing_i is not None:
                    vlist[existing_i] = vrec
                else:
                    vlist.append(vrec)
                vlist.sort(key=lambda x: int(x["vlan_id"]))
                vlans_imported += 1

        # Import Port_Mapping links
        if link_rows:
            if mode == "replace" or is_doc_workbook:
                if is_doc_workbook:
                    imported_sites = {lr["site_code"] for lr in link_rows}
                    ws["links"] = [l for l in ws["links"] if l.get("site_code") not in imported_sites]
            ws["links"].extend(link_rows)
            links_imported = len(link_rows)

        if ap_rows:
            imported_sites = {a["site_code"] for a in ap_rows}
            ws["access_points"] = [a for a in ws.get("access_points", []) if a.get("site_code") not in imported_sites]
            ws["access_points"].extend(ap_rows)

        _save_ws(ws)

    return {
        "ok": True,
        "workbook_detected": is_doc_workbook,
        "added": added,
        "updated": updated,
        "skipped": skipped,
        "creds_created": creds_created,
        "vlans_imported": vlans_imported,
        "links_imported": links_imported,
        "aps_imported": len(ap_rows),
        "errors": errors[:20],
        "workspace": get_workspace_snapshot(),
    }


def import_vlans_batch(
    content_bytes: bytes | None = None,
    filename: str = "",
    text_content: str = "",
    default_site: str = "DEFAULT",
) -> dict[str, Any]:
    ext = Path(filename).suffix.lower() if filename else ""
    rows: list[dict[str, str]] = []

    if content_bytes and ext == ".xlsx":
        wb = openpyxl.load_workbook(io.BytesIO(content_bytes), data_only=True)
        ws = wb["VLAN_IP_Subnet"] if "VLAN_IP_Subnet" in wb.sheetnames else wb.active
        headers = [ws.cell(1, c).value for c in range(1, ws.max_column + 1)]
        hmap = _map_headers(headers, VLAN_HEADER_ALIASES)
        if "vlan_id" not in hmap:
            raise ValueError("Excel must have a 'vlan_id' or 'VLAN' column header in row 1.")
        for r in range(2, ws.max_row + 1):
            rvals = [ws.cell(r, c).value for c in range(1, ws.max_column + 1)]
            if any(v is not None and str(v).strip() for v in rvals):
                rows.append({k: _get_cell(rvals, hmap, k) for k in VLAN_HEADER_ALIASES})
    else:
        txt = content_bytes.decode("utf-8-sig", errors="ignore") if content_bytes else text_content
        lines = [l.strip() for l in (txt or "").splitlines() if l.strip() and not l.strip().startswith("#")]
        if not lines:
            raise ValueError("No VLAN rows provided.")
        delim = "\t" if "\t" in lines[0] else (";" if ";" in lines[0] else ",")
        reader = csv.reader(io.StringIO("\n".join(lines)), delimiter=delim)
        raw_rows = list(reader)
        hmap = _map_headers(raw_rows[0], VLAN_HEADER_ALIASES)
        if "vlan_id" in hmap:
            for r in raw_rows[1:]:
                rows.append({k: _get_cell(r, hmap, k) for k in VLAN_HEADER_ALIASES})
        else:
            for r in raw_rows:
                if len(r) >= 2:
                    rows.append(
                        {
                            "site_code": default_site,
                            "vlan_id": r[0],
                            "name": r[1],
                            "cidr": r[2] if len(r) > 2 else "",
                            "gateway": r[3] if len(r) > 3 else "",
                            "remarks": r[4] if len(r) > 4 else "",
                        }
                    )

    imported = 0
    with _LOCK:
        ws = _load_ws()
        site_codes = {s["code"].upper() for s in ws["sites"]}
        for vr in rows:
            sc = (vr.get("site_code") or default_site or "DEFAULT").strip().upper()
            m = re.search(r"(\d+)", str(vr.get("vlan_id", "")))
            if not m:
                continue
            vid = int(m.group(1))
            if not (1 <= vid <= 4094):
                continue
            if sc not in site_codes:
                ws["sites"].append(
                    {"code": sc, "name": sc, "folder": _safe_folder_name(sc), "gw": "", "tz": "", "cred_id": ""}
                )
                site_codes.add(sc)
            vlist = ws["vlans"].setdefault(sc, [])
            rec = {
                "vlan_id": vid,
                "name": (vr.get("name") or f"VLAN{vid}").strip(),
                "cidr": (vr.get("cidr") or "").strip(),
                "mask": (vr.get("mask") or "").strip(),
                "gateway": (vr.get("gateway") or "").strip(),
                "usable_range": (vr.get("usable_range") or "").strip(),
                "status": (vr.get("status") or "up").strip(),
                "remarks": (vr.get("remarks") or "").strip(),
            }
            ei = next((i for i, v in enumerate(vlist) if int(v["vlan_id"]) == vid), None)
            if ei is not None:
                vlist[ei] = rec
            else:
                vlist.append(rec)
            vlist.sort(key=lambda x: int(x["vlan_id"]))
            imported += 1
        _save_ws(ws)

    return {"ok": True, "imported": imported, "workspace": get_workspace_snapshot()}


def export_devices_csv() -> str:
    """Export device inventory as CSV (never includes plaintext passwords)."""
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(
        ["site_code", "hostname", "ip", "role", "model", "sn", "ios", "mac", "device_type", "remarks"]
    )
    with _LOCK:
        ws = _load_ws()
        for d in ws["devices"]:
            writer.writerow(
                [
                    d.get("site_code", ""),
                    d.get("hostname", ""),
                    d.get("ip", ""),
                    d.get("role", ""),
                    d.get("model", ""),
                    d.get("sn", ""),
                    d.get("ios", ""),
                    d.get("mac", ""),
                    d.get("device_type", "cisco_ios"),
                    d.get("remarks", ""),
                ]
            )
    return buf.getvalue()


def sample_devices_csv() -> str:
    sample_path = APP_DIR / "examples" / "sample_devices.csv"
    if sample_path.is_file():
        return sample_path.read_text(encoding="utf-8")
    return (
        "site_code,hostname,ip,role,model,sn,device_type,username,password,remarks\n"
        "SITE-HQ,HQ-CORE-01,10.10.0.1,Core (L3),C9300-24T,FOC00000001,cisco_ios,,,Core switch\n"
        "SITE-HQ,HQ-ACC-01,10.10.0.11,Access / Dist (L2),WS-C2960X-24PS-L,FOC00000002,cisco_ios,,,Floor 1\n"
        "SITE-BR,BR-CORE-01,10.20.0.1,Core (L3),Aruba 6300M,VN00000001,aruba_aoscx,,,Branch core\n"
    )


def sample_vlans_csv() -> str:
    sample_path = APP_DIR / "examples" / "sample_vlans.csv"
    if sample_path.is_file():
        return sample_path.read_text(encoding="utf-8")
    return (
        "site_code,vlan_id,name,cidr,mask,gateway,status,remarks\n"
        "SITE-HQ,10,MGMT,10.10.10.0/24,255.255.255.0,10.10.10.1,up,Management VLAN\n"
        "SITE-HQ,20,USERS,10.10.20.0/24,255.255.255.0,10.10.20.1,up,Office Users\n"
        "SITE-HQ,30,CCTV,10.10.30.0/24,255.255.255.0,10.10.30.1,up,IP Cameras\n"
    )


# ---------------------------------------------------------------------------
# OUI Lookup
# ---------------------------------------------------------------------------
def load_oui_db() -> dict[int, dict[str, str]]:
    global _OUI_DB
    if _OUI_DB is not None:
        return _OUI_DB
    db: dict[int, dict[str, str]] = {36: {}, 28: {}, 24: dict(BUILTIN_OUI_FALLBACK)}
    for bits, fname in ((36, "oui36.csv"), (28, "mam.csv"), (24, "oui.csv")):
        fpath = OUI_CACHE_DIR / fname
        if not fpath.is_file():
            continue
        hex_len = bits // 4
        try:
            with fpath.open("r", encoding="utf-8", errors="ignore", newline="") as f:
                reader = csv.reader(f)
                next(reader, None)
                for row in reader:
                    if len(row) >= 3:
                        prefix = row[1].strip().upper()
                        vendor = row[2].strip()
                        if len(prefix) == hex_len and vendor:
                            db[bits][prefix] = vendor
        except Exception:
            pass
    _OUI_DB = db
    return db


def lookup_oui(mac: str) -> str:
    cleaned = re.sub(r"[^0-9A-Fa-f]", "", mac or "").upper()
    if len(cleaned) < 6:
        return ""
    db = load_oui_db()
    for bits in (36, 28, 24):
        hex_len = bits // 4
        if len(cleaned) >= hex_len:
            hit = db[bits].get(cleaned[:hex_len])
            if hit:
                return hit
    return ""


# ---------------------------------------------------------------------------
# Baselines & Backups Discovery (local data/backups + optional env dirs)
# ---------------------------------------------------------------------------
def _extra_backup_dirs() -> list[Path]:
    raw = os.environ.get("NETOPS_EXTRA_BACKUP_DIRS", "").strip()
    if not raw:
        return []
    out: list[Path] = []
    for part in raw.split(os.pathsep):
        p = Path(part.strip())
        if p.is_dir():
            out.append(p.resolve())
    return out


def extract_ts_section(txt: str, cmd: str) -> str:
    m = re.search(
        rf"-+\s*{re.escape(cmd)}\s*-+\s*(.*?)(?=\n-+\s*show |\n-+\s*dir |\Z)",
        txt,
        re.S | re.I,
    )
    return m.group(1).strip() if m else ""


def extract_cmd_section(txt: str, cmd: str) -> str:
    m = re.search(
        rf"COMMAND:\s*{re.escape(cmd)}\s*=+\s*(.*?)(?=\n=+\nCOMMAND:|\Z)",
        txt,
        re.S | re.I,
    )
    return m.group(1).strip() if m else ""


def list_baselines_for_ip(ip: str) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    if BACKUPS_DIR.is_dir():
        for p in sorted(BACKUPS_DIR.rglob(f"{ip}_*_running-config.txt"), reverse=True):
            rel = str(p.relative_to(BACKUPS_DIR)).replace("\\", "/")
            batch = rel.split("/")[0]
            items.append(
                {
                    "id": f"app:{rel}",
                    "label": f"Backup ({batch}) - {p.name}",
                    "kind": "running-config",
                    "mtime": p.stat().st_mtime,
                }
            )
    for idx, xdir in enumerate(_extra_backup_dirs()):
        for pat, kind in ((f"{ip}_*_running-config.txt", "running-config"), (f"{ip}_*_tech-support.txt", "tech-support")):
            for p in sorted(xdir.rglob(pat), reverse=True):
                rel = str(p.relative_to(xdir)).replace("\\", "/")
                items.append(
                    {
                        "id": f"ext{idx}:{rel}",
                        "label": f"External ({xdir.name}) - {p.name}",
                        "kind": kind,
                        "mtime": p.stat().st_mtime,
                    }
                )
    items.sort(key=lambda x: x["mtime"], reverse=True)
    return items


def read_baseline_config(baseline_id: str) -> tuple[str, str]:
    if ":" not in baseline_id:
        raise ValueError("Invalid baseline_id format")
    prefix, rel = baseline_id.split(":", 1)
    if prefix == "app":
        root = BACKUPS_DIR
    elif prefix.startswith("ext") and prefix[3:].isdigit():
        extras = _extra_backup_dirs()
        idx = int(prefix[3:])
        if idx >= len(extras):
            raise FileNotFoundError(f"External backup root missing: {baseline_id}")
        root = extras[idx]
    else:
        raise ValueError(f"Unknown baseline prefix: {prefix}")
    target = (root / rel).resolve()
    if not str(target).startswith(str(root.resolve())) or not target.is_file():
        raise FileNotFoundError(f"Baseline file not found: {baseline_id}")
    txt = target.read_text(encoding="utf-8", errors="ignore")
    if "tech-support" in target.name.lower():
        return f"Tech-Support ({target.name})", extract_ts_section(txt, "show running-config")
    return f"Backup ({target.name})", txt


def find_latest_audit_status(ip: str) -> tuple[str, str]:
    """Search data/backups and extra backup dirs for latest audit status snapshot."""
    candidates: list[Path] = []
    if BACKUPS_DIR.is_dir():
        candidates.extend(BACKUPS_DIR.rglob(f"{ip}_*_audit.txt"))
    for xdir in _extra_backup_dirs():
        candidates.extend(xdir.rglob(f"{ip}_*_access-audit.txt"))
        candidates.extend(xdir.rglob(f"{ip}_*_audit.txt"))
    if not candidates:
        return "", ""
    candidates.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    latest = candidates[0]
    txt = latest.read_text(encoding="utf-8", errors="ignore")
    return f"Audit ({latest.name})", extract_cmd_section(txt, "show interfaces status")


def load_cached_switch_data(ip: str, hostname: str = "") -> dict[str, Any] | None:
    """Load offline CLI outputs from app backups/audits or optional NETOPS_LIVE_CACHE_JSON."""
    data: dict[str, str] = {}
    sources: list[str] = []

    live_cache_env = os.environ.get("NETOPS_LIVE_CACHE_JSON", "").strip()
    cache_candidates = [DATA_DIR / "live_cache.json"]
    if live_cache_env:
        cache_candidates.insert(0, Path(live_cache_env))
    for cp in cache_candidates:
        if cp.is_file():
            try:
                records = json_loads(cp.read_text(encoding="utf-8"))
                for r in records:
                    if r.get("ip") == ip and r.get("ok") and r.get("data"):
                        return {"source": f"cache ({cp.name})", "data": r["data"]}
            except Exception:
                pass

    if BACKUPS_DIR.is_dir():
        cfgs = sorted(BACKUPS_DIR.rglob(f"{ip}_*_running-config.txt"), key=lambda p: p.stat().st_mtime, reverse=True)
        if cfgs:
            data["show running-config"] = cfgs[0].read_text(encoding="utf-8", errors="ignore")
            sources.append(f"backup ({cfgs[0].name})")
        auds = sorted(BACKUPS_DIR.rglob(f"{ip}_*_audit.txt"), key=lambda p: p.stat().st_mtime, reverse=True)
        if auds:
            aud = auds[0].read_text(encoding="utf-8", errors="ignore")
            for cmd in (
                "show interfaces status",
                "show interfaces trunk",
                "show vlan brief",
                "show cdp neighbors detail",
                "show lldp neighbors detail",
                "show power inline",
                "show mac address-table dynamic",
            ):
                sec = extract_cmd_section(aud, cmd)
                if sec:
                    data[cmd] = sec
            sources.append(f"audit ({auds[0].name})")

    if data.get("show running-config") or data.get("show interfaces status"):
        return {"source": " + ".join(sources), "data": data}
    return None
