"""Isometric SVG topology engine and gallery asset manager.

Embeds reusable 3D isometric network icon symbols (core/access/PoE/CCTV switches,
SD-WAN, ISP modem, AP active/offline, WLC, firewall, server) directly into each
generated SVG so exported files stay crisp, standalone, and offline-friendly.
"""

from __future__ import annotations

import base64
import html
import json
import math
import re
import threading
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from storage import TOPOLOGIES_DIR, ensure_dirs

_LOCK = threading.RLock()
META_FILE = TOPOLOGIES_DIR / "meta.json"

# Reusable SVG <defs> symbols extracted from isometric network diagrams + firewall/server
ISOMETRIC_DEFS = """  <defs>
    <filter id="ap-shadow" x="-15%" y="-15%" width="135%" height="140%">
      <feDropShadow dx="1" dy="3" stdDeviation="3" flood-color="#0F172A" flood-opacity="0.18"/>
    </filter>
    <linearGradient id="ap-face" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0%" stop-color="#FFFFFF"/>
      <stop offset="70%" stop-color="#F1F5F9"/>
      <stop offset="100%" stop-color="#CBD5E1"/>
    </linearGradient>
    <linearGradient id="modem-top" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0%" stop-color="#DC2626"/>
      <stop offset="100%" stop-color="#991B1B"/>
    </linearGradient>

    <g id="sw-l2">
      <polygon points="8,18 60,18 74,8 22,8" fill="#1E293B" stroke="#0F172A" stroke-width="1.2"/>
      <polygon points="8,18 60,18 60,42 8,42" fill="#0F172A" stroke="#020617" stroke-width="1.2"/>
      <polygon points="60,18 74,8 74,32 60,42" fill="#334155" stroke="#0F172A" stroke-width="1.2"/>
      <path d="M23,13 L39,13 M36,11 L39,13 L36,15" stroke="#FFFFFF" stroke-width="1.7" fill="none" stroke-linecap="round"/>
      <path d="M57,13 L41,13 M44,11 L41,13 L44,15" stroke="#FFFFFF" stroke-width="1.7" fill="none" stroke-linecap="round"/>
      <rect x="13" y="25" width="42" height="6" rx="1" fill="#334155"/>
      <circle cx="17" cy="28" r="1.3" fill="#22C55E"/>
      <circle cx="22" cy="28" r="1.3" fill="#22C55E"/>
      <circle cx="27" cy="28" r="1.3" fill="#22C55E"/>
      <circle cx="32" cy="28" r="1.3" fill="#38BDF8"/>
      <circle cx="37" cy="28" r="1.3" fill="#22C55E"/>
      <circle cx="49" cy="28" r="1.3" fill="#38BDF8"/>
    </g>

    <g id="sw-instanton">
      <polygon points="8,18 60,18 74,8 22,8" fill="#0F766E" stroke="#134E4A" stroke-width="1.2"/>
      <polygon points="8,18 60,18 60,42 8,42" fill="#115E59" stroke="#042F2E" stroke-width="1.2"/>
      <polygon points="60,18 74,8 74,32 60,42" fill="#14B8A6" stroke="#134E4A" stroke-width="1.2"/>
      <path d="M23,13 L39,13 M36,11 L39,13 L36,15" stroke="#FFFFFF" stroke-width="1.7" fill="none" stroke-linecap="round"/>
      <path d="M57,13 L41,13 M44,11 L41,13 L44,15" stroke="#FFFFFF" stroke-width="1.7" fill="none" stroke-linecap="round"/>
      <rect x="13" y="25" width="42" height="6" rx="1" fill="#042F2E"/>
      <circle cx="18" cy="28" r="1.3" fill="#4ADE80"/>
      <circle cx="24" cy="28" r="1.3" fill="#4ADE80"/>
      <circle cx="30" cy="28" r="1.3" fill="#FDE047"/>
      <circle cx="48" cy="28" r="1.3" fill="#4ADE80"/>
    </g>

    <g id="sw-cctv">
      <polygon points="8,18 60,18 74,8 22,8" fill="#475569" stroke="#1E293B" stroke-width="1.2"/>
      <polygon points="8,18 60,18 60,42 8,42" fill="#334155" stroke="#0F172A" stroke-width="1.2"/>
      <polygon points="60,18 74,8 74,32 60,42" fill="#64748B" stroke="#1E293B" stroke-width="1.2"/>
      <text x="34" y="34" fill="#F8FAFC" font-size="8.5" font-weight="700" text-anchor="middle">NVR/CCTV</text>
    </g>

    <g id="sw-core">
      <polygon points="8,24 68,24 88,8 28,8" fill="#1E3A8A" stroke="#0F172A" stroke-width="1.4"/>
      <polygon points="8,24 68,24 68,62 8,62" fill="#0F172A" stroke="#020617" stroke-width="1.4"/>
      <polygon points="68,24 88,8 88,46 68,62" fill="#1E40AF" stroke="#0F172A" stroke-width="1.4"/>
      <circle cx="38" cy="43" r="13" fill="#1E3A8A" stroke="#93C5FD" stroke-width="1.5"/>
      <path d="M38,34 L38,52 M34,37 L38,33 L42,37 M34,49 L38,53 L42,49" stroke="#FFFFFF" stroke-width="1.8" fill="none" stroke-linecap="round"/>
      <path d="M29,43 L47,43 M32,39 L28,43 L32,47 M44,39 L48,43 L44,47" stroke="#FFFFFF" stroke-width="1.8" fill="none" stroke-linecap="round"/>
      <path d="M28,16 L54,16 M50,13.5 L54,16 L50,18.5" stroke="#93C5FD" stroke-width="1.8" fill="none" stroke-linecap="round"/>
      <path d="M64,12 L38,12 M42,9.5 L38,12 L42,14.5" stroke="#FFFFFF" stroke-width="1.8" fill="none" stroke-linecap="round"/>
    </g>

    <g id="sdwan-box">
      <rect x="2" y="4" width="132" height="34" rx="3" fill="#1F2937" stroke="#111827" stroke-width="1.5"/>
      <rect x="8" y="10" width="120" height="22" rx="2" fill="#374151"/>
      <rect x="14" y="15" width="14" height="11" rx="1" fill="#38BDF8"/>
      <rect x="34" y="14" width="10" height="12" rx="1" fill="#111827" stroke="#9CA3AF" stroke-width="0.8"/>
      <rect x="47" y="14" width="10" height="12" rx="1" fill="#111827" stroke="#9CA3AF" stroke-width="0.8"/>
      <rect x="60" y="14" width="10" height="12" rx="1" fill="#111827" stroke="#9CA3AF" stroke-width="0.8"/>
      <rect x="73" y="14" width="10" height="12" rx="1" fill="#111827" stroke="#9CA3AF" stroke-width="0.8"/>
      <rect x="86" y="14" width="10" height="12" rx="1" fill="#111827" stroke="#9CA3AF" stroke-width="0.8"/>
      <rect x="99" y="14" width="10" height="12" rx="1" fill="#111827" stroke="#9CA3AF" stroke-width="0.8"/>
      <circle cx="118" cy="17" r="2" fill="#22C55E"/>
      <circle cx="118" cy="24" r="2" fill="#38BDF8"/>
    </g>

    <g id="isp-modem">
      <polygon points="8,14 38,4 48,14 18,24" fill="url(#modem-top)" stroke="#7F1D1D" stroke-width="1.2"/>
      <polygon points="8,14 18,24 18,38 8,28" fill="#F8FAFC" stroke="#475569" stroke-width="1.2"/>
      <polygon points="18,24 48,14 48,28 18,38" fill="#E2E8F0" stroke="#475569" stroke-width="1.2"/>
      <circle cx="25" cy="28" r="1.4" fill="#22C55E"/>
      <circle cx="31" cy="26" r="1.4" fill="#22C55E"/>
      <circle cx="37" cy="24" r="1.4" fill="#38BDF8"/>
    </g>

    <g id="aruba-ap" filter="url(#ap-shadow)">
      <rect x="2" y="2" width="44" height="44" rx="9" fill="url(#ap-face)" stroke="#94A3B8" stroke-width="1.2"/>
      <rect x="6" y="6" width="36" height="36" rx="7" fill="#FFFFFF" stroke="#E2E8F0" stroke-width="0.8"/>
      <text x="24" y="27" fill="#94A3B8" font-size="8" font-weight="700" text-anchor="middle">aruba</text>
      <circle cx="13" cy="34" r="1.8" fill="#22C55E"/>
      <circle cx="19" cy="34" r="1.8" fill="#22C55E"/>
    </g>

    <g id="aruba-ap-off">
      <rect x="2" y="2" width="44" height="44" rx="9" fill="#F8FAFC" stroke="#94A3B8" stroke-width="1.5" stroke-dasharray="4,3"/>
      <text x="24" y="27" fill="#94A3B8" font-size="8" font-weight="700" text-anchor="middle">aruba</text>
      <circle cx="13" cy="34" r="1.8" fill="#94A3B8"/>
    </g>

    <g id="wlc-box">
      <rect x="2" y="4" width="60" height="28" rx="3" fill="#0369A1" stroke="#0F172A" stroke-width="1.3"/>
      <rect x="7" y="10" width="38" height="16" rx="1.5" fill="#075985"/>
      <circle cx="52" cy="14" r="2" fill="#4ADE80"/>
      <circle cx="52" cy="21" r="2" fill="#38BDF8"/>
      <text x="26" y="21" fill="#FFFFFF" font-size="8.5" font-weight="700" text-anchor="middle">WLC</text>
    </g>

    <g id="firewall-box">
      <polygon points="8,18 66,18 82,7 24,7" fill="#B91C1C" stroke="#7F1D1D" stroke-width="1.2"/>
      <polygon points="8,18 66,18 66,46 8,46" fill="#991B1B" stroke="#450A0A" stroke-width="1.2"/>
      <polygon points="66,18 82,7 82,35 66,46" fill="#DC2626" stroke="#7F1D1D" stroke-width="1.2"/>
      <line x1="8" y1="27" x2="66" y2="27" stroke="#FCA5A5" stroke-width="0.9" stroke-opacity="0.7"/>
      <line x1="8" y1="36" x2="66" y2="36" stroke="#FCA5A5" stroke-width="0.9" stroke-opacity="0.7"/>
      <line x1="27" y1="18" x2="27" y2="27" stroke="#FCA5A5" stroke-width="0.9" stroke-opacity="0.7"/>
      <line x1="47" y1="18" x2="47" y2="27" stroke="#FCA5A5" stroke-width="0.9" stroke-opacity="0.7"/>
      <line x1="18" y1="27" x2="18" y2="36" stroke="#FCA5A5" stroke-width="0.9" stroke-opacity="0.7"/>
      <line x1="38" y1="27" x2="38" y2="36" stroke="#FCA5A5" stroke-width="0.9" stroke-opacity="0.7"/>
      <line x1="56" y1="27" x2="56" y2="36" stroke="#FCA5A5" stroke-width="0.9" stroke-opacity="0.7"/>
      <text x="37" y="43.5" fill="#FFFFFF" font-size="6.8" font-weight="700" text-anchor="middle">FIREWALL</text>
    </g>

    <g id="server-box">
      <polygon points="10,12 46,12 58,4 22,4" fill="#334155" stroke="#0F172A" stroke-width="1.2"/>
      <polygon points="10,12 46,12 46,56 10,56" fill="#0F172A" stroke="#020617" stroke-width="1.2"/>
      <polygon points="46,12 58,4 58,48 46,56" fill="#1E293B" stroke="#0F172A" stroke-width="1.2"/>
      <rect x="14" y="17" width="28" height="8" rx="1" fill="#1E293B" stroke="#475569" stroke-width="0.7"/>
      <rect x="14" y="29" width="28" height="8" rx="1" fill="#1E293B" stroke="#475569" stroke-width="0.7"/>
      <rect x="14" y="41" width="28" height="8" rx="1" fill="#1E293B" stroke="#475569" stroke-width="0.7"/>
      <circle cx="37" cy="21" r="1.4" fill="#22C55E"/>
      <circle cx="37" cy="33" r="1.4" fill="#22C55E"/>
      <circle cx="37" cy="45" r="1.4" fill="#38BDF8"/>
    </g>

    <g id="router-box">
      <ellipse cx="41" cy="34" rx="34" ry="13" fill="#0369A1" stroke="#0C4A6E" stroke-width="1.3"/>
      <rect x="7" y="16" width="68" height="18" fill="#0284C7"/>
      <line x1="7" y1="16" x2="7" y2="34" stroke="#0C4A6E" stroke-width="1.3"/>
      <line x1="75" y1="16" x2="75" y2="34" stroke="#0C4A6E" stroke-width="1.3"/>
      <ellipse cx="41" cy="16" rx="34" ry="13" fill="#0EA5E9" stroke="#0C4A6E" stroke-width="1.3"/>
      <path d="M23,13 L36,13 M33,10.5 L36,13 L33,15.5" stroke="#FFFFFF" stroke-width="1.7" fill="none" stroke-linecap="round"/>
      <path d="M59,19 L46,19 M49,16.5 L46,19 L49,21.5" stroke="#FFFFFF" stroke-width="1.7" fill="none" stroke-linecap="round"/>
      <path d="M41,7 L41,14 M38.5,11.5 L41,14 L43.5,11.5" stroke="#E0F2FE" stroke-width="1.6" fill="none" stroke-linecap="round"/>
      <path d="M41,25 L41,18 M38.5,20.5 L41,18 L43.5,20.5" stroke="#E0F2FE" stroke-width="1.6" fill="none" stroke-linecap="round"/>
      <text x="41" y="42" fill="#E0F2FE" font-size="6.4" font-weight="700" text-anchor="middle">ROUTER</text>
    </g>

    <g id="cloud-wan" filter="url(#ap-shadow)">
      <path d="M24,42 C12,42 6,34 8,25 C10,17 18,13 26,15 C30,6 44,3 54,10 C62,6 75,11 76,20 C84,21 90,27 88,34 C86,40 80,42 72,42 Z" fill="#E0F2FE" stroke="#0284C7" stroke-width="1.6"/>
      <path d="M27,37 C19,37 14,32 15,26 C16,21 22,18 28,19 C32,12 43,10 51,15 C58,12 67,16 68,23 C74,24 79,28 77,33 C76,36 72,37 66,37 Z" fill="#FFFFFF" fill-opacity="0.7"/>
      <text x="48" y="31" fill="#0369A1" font-size="10.5" font-weight="800" text-anchor="middle">WAN / ISP</text>
    </g>

    <g id="loadbalancer-box">
      <polygon points="8,18 62,18 76,8 22,8" fill="#5B21B6" stroke="#2E1065" stroke-width="1.2"/>
      <polygon points="8,18 62,18 62,42 8,42" fill="#4C1D95" stroke="#1E1B4B" stroke-width="1.2"/>
      <polygon points="62,18 76,8 76,32 62,42" fill="#6D28D9" stroke="#2E1065" stroke-width="1.2"/>
      <path d="M18,30 L32,30 L42,23 L52,23 M42,30 L52,30 M32,30 L42,37 L52,37" stroke="#EDE9FE" stroke-width="1.6" fill="none" stroke-linecap="round"/>
      <circle cx="53" cy="23" r="1.5" fill="#4ADE80"/>
      <circle cx="53" cy="30" r="1.5" fill="#38BDF8"/>
      <circle cx="53" cy="37" r="1.5" fill="#4ADE80"/>
    </g>

    <g id="vpn-gw">
      <polygon points="8,18 62,18 76,8 22,8" fill="#047857" stroke="#064E3B" stroke-width="1.2"/>
      <polygon points="8,18 62,18 62,42 8,42" fill="#065F46" stroke="#022C22" stroke-width="1.2"/>
      <polygon points="62,18 76,8 76,32 62,42" fill="#059669" stroke="#064E3B" stroke-width="1.2"/>
      <rect x="27" y="28" width="16" height="10" rx="1.8" fill="#D1FAE5" stroke="#064E3B" stroke-width="0.9"/>
      <path d="M31,28 L31,25 A4,4 0 0,1 39,25 L39,28" fill="none" stroke="#D1FAE5" stroke-width="2" stroke-linecap="round"/>
      <circle cx="35" cy="33" r="1.5" fill="#065F46"/>
      <circle cx="17" cy="26" r="1.6" fill="#4ADE80"/>
      <circle cx="17" cy="34" r="1.6" fill="#38BDF8"/>
    </g>
  </defs>"""

# Geometry (width, height, layer) for each icon symbol
ICON_META: dict[str, dict[str, Any]] = {
    "cloud-wan": {"label": "Cloud / WAN / MPLS", "w": 96, "h": 52, "layer": 0, "category": "WAN"},
    "isp-modem": {"label": "ISP / WAN Modem", "w": 56, "h": 42, "layer": 0, "category": "WAN"},
    "router-box": {"label": "Router (MikroTik/Cisco/VyOS)", "w": 82, "h": 52, "layer": 1, "category": "Routing"},
    "sdwan-box": {"label": "SD-WAN Appliance", "w": 136, "h": 42, "layer": 1, "category": "Edge"},
    "firewall-box": {"label": "Firewall (Forti/PA/ASA)", "w": 88, "h": 52, "layer": 1, "category": "Security"},
    "vpn-gw": {"label": "VPN Gateway", "w": 82, "h": 48, "layer": 1, "category": "Security"},
    "loadbalancer-box": {"label": "Load Balancer / ADC (F5)", "w": 82, "h": 48, "layer": 1, "category": "Edge"},
    "wlc-box": {"label": "Wireless Controller", "w": 64, "h": 36, "layer": 1, "category": "Wireless"},
    "sw-core": {"label": "Core Switch (L3)", "w": 96, "h": 68, "layer": 2, "category": "Core"},
    "sw-l2": {"label": "Access / Dist Switch", "w": 82, "h": 48, "layer": 3, "category": "Switching"},
    "sw-instanton": {"label": "Smart / InstantOn Switch", "w": 82, "h": 48, "layer": 3, "category": "Switching"},
    "sw-cctv": {"label": "CCTV / NVR Switch", "w": 82, "h": 48, "layer": 3, "category": "Switching"},
    "server-box": {"label": "Server / Rack Host", "w": 64, "h": 60, "layer": 3, "category": "Compute"},
    "aruba-ap": {"label": "Access Point (Online)", "w": 48, "h": 48, "layer": 4, "category": "Wireless"},
    "aruba-ap-off": {"label": "Access Point (Offline)", "w": 48, "h": 48, "layer": 4, "category": "Wireless"},
}


def get_icon_catalog() -> dict[str, Any]:
    return {
        "defs": ISOMETRIC_DEFS,
        "icons": [
            {"id": k, "label": v["label"], "category": v["category"], "w": v["w"], "h": v["h"], "layer": v["layer"]}
            for k, v in ICON_META.items()
        ],
    }


def _guess_icon(node: dict[str, Any]) -> str:
    icon = (node.get("icon") or "").strip()
    if icon in ICON_META:
        return icon
    blob = f"{node.get('role', '')} {node.get('model', '')} {node.get('hostname', '')}".lower()
    if any(k in blob for k in ("cloud", "mpls", "internet")):
        return "cloud-wan"
    if any(k in blob for k in ("modem", "isp", "ont")):
        return "isp-modem"
    if any(k in blob for k in ("load balancer", "loadbalancer", "f5", "big-ip", "adc", "lb-")):
        return "loadbalancer-box"
    if "vpn" in blob and "firewall" not in blob:
        return "vpn-gw"
    if any(k in blob for k in ("firewall", "fortigate", "palo", "asa", "ftd", "srx", "checkpoint", "check point", "sophos", "fw-")):
        return "firewall-box"
    if "sd-wan" in blob or "edgeconnect" in blob or "sdwan" in blob:
        return "sdwan-box"
    if "wlc" in blob or "controller" in blob:
        return "wlc-box"
    if any(k in blob for k in ("mikrotik", "router", "ccr", "rb4", "rb5", "isr", "asr", "vyos", "edgerouter", "mx2", "mx4")):
        return "router-box"
    if "core" in blob or "l3" in blob or "6300" in blob or "3850" in blob or "9300" in blob:
        return "sw-core"
    if "instant on" in blob or "1930" in blob:
        return "sw-instanton"
    if "cctv" in blob or "nvr" in blob:
        return "sw-cctv"
    if "server" in blob and "accs" not in blob and "switch" not in blob and "ws-c" not in blob:
        return "server-box"
    if "ap" in blob.split("-") or "access point" in blob:
        return "aruba-ap-off" if "off" in str(node.get("status", "")).lower() else "aruba-ap"
    return "sw-l2"


def _esc(val: Any) -> str:
    return html.escape(str(val or ""), quote=True)


def render_topology_svg(
    title: str,
    nodes: list[dict[str, Any]],
    links: list[dict[str, Any]],
    subtitle: str = "",
    theme: str = "light",
) -> str:
    """Render a crisp, zoomable, clickable 5-layer isometric SVG network diagram."""
    dark = (theme or "light").lower() == "dark"

    pal = (
        {
            "bg": "#0B1220",
            "grid": "#172033",
            "header_bg": "#111C33",
            "header_border": "#3B82F6",
            "header_fg": "#F8FAFC",
            "sub_fg": "#94A3B8",
            "label_fg": "#F1F5F9",
            "meta_fg": "#93C5FD",
            "muted_fg": "#94A3B8",
            "pill_bg": "#0F172A",
            "pill_border": "#334155",
            "pill_fg": "#CBD5E1",
            "legend_bg": "#111C33",
            "legend_border": "#1E293B",
            "link_core": "#60A5FA",
            "link_wan": "#F87171",
            "link_access": "#64748B",
            "link_ap": "#2DD4BF",
            "zone_bg": "#0F172A",
            "zone_border": "#1E293B",
        }
        if dark
        else {
            "bg": "#FFFFFF",
            "grid": "#F1F5F9",
            "header_bg": "#1E3A8A",
            "header_border": "#60A5FA",
            "header_fg": "#FFFFFF",
            "sub_fg": "#475569",
            "label_fg": "#0F172A",
            "meta_fg": "#1D4ED8",
            "muted_fg": "#64748B",
            "pill_bg": "#FFFFFF",
            "pill_border": "#CBD5E1",
            "pill_fg": "#334155",
            "legend_bg": "#F8FAFC",
            "legend_border": "#E2E8F0",
            "link_core": "#2563EB",
            "link_wan": "#DC2626",
            "link_access": "#475569",
            "link_ap": "#0D9488",
            "zone_bg": "#F8FAFC",
            "zone_border": "#E2E8F0",
        }
    )

    # Deduplicate & normalize nodes
    norm_nodes: list[dict[str, Any]] = []
    node_by_key: dict[str, dict[str, Any]] = {}
    for raw in nodes:
        nid = str(raw.get("id") or raw.get("hostname") or raw.get("ip") or uuid.uuid4().hex[:6]).strip()
        if not nid:
            continue
        icon = _guess_icon(raw)
        imeta = ICON_META[icon]
        layer = int(raw.get("layer")) if raw.get("layer") is not None else imeta["layer"]
        n = {
            "id": nid,
            "hostname": str(raw.get("hostname") or nid).strip(),
            "ip": str(raw.get("ip") or "").strip(),
            "model": str(raw.get("model") or "").strip(),
            "role": str(raw.get("role") or "").strip(),
            "icon": icon,
            "w": imeta["w"],
            "h": imeta["h"],
            "layer": max(0, min(4, layer)),
            "x": 0.0,
            "y": 0.0,
        }
        norm_nodes.append(n)
        node_by_key[nid.lower()] = n
        node_by_key[n["hostname"].lower()] = n
        if n["ip"]:
            node_by_key[n["ip"].lower()] = n

    if not norm_nodes:
        norm_nodes.append(
            {
                "id": "empty",
                "hostname": "No devices found",
                "ip": "",
                "model": "Import devices or run live CDP/LLDP discovery",
                "role": "",
                "icon": "sw-l2",
                "w": 82,
                "h": 48,
                "layer": 2,
                "x": 500.0,
                "y": 300.0,
            }
        )

    # Group by layer and compute wrapped rows for large layers
    layers: dict[int, list[dict[str, Any]]] = {i: [] for i in range(5)}
    for n in norm_nodes:
        layers[n["layer"]].append(n)

    max_per_row = {0: 8, 1: 6, 2: 6, 3: 8, 4: 10}
    x_gap = {0: 210, 1: 270, 2: 260, 3: 245, 4: 170}
    row_height = {0: 155, 1: 175, 2: 195, 3: 190, 4: 165}

    layer_rows: dict[int, list[list[dict[str, Any]]]] = {}
    max_canvas_w = 1400
    for lyr in range(5):
        items = layers[lyr]
        if not items:
            continue
        cap = max_per_row[lyr]
        chunks = [items[i : i + cap] for i in range(0, len(items), cap)]
        layer_rows[lyr] = chunks
        for ch in chunks:
            w_needed = len(ch) * x_gap[lyr] + 220
            if w_needed > max_canvas_w:
                max_canvas_w = w_needed

    canvas_w = max(1400, min(3800, max_canvas_w))
    margin_x = 110
    cur_y = 145
    layer_bands: list[tuple[int, float, float]] = []

    layer_names = {
        0: "WAN / ISP LAYER",
        1: "EDGE / SD-WAN / SECURITY",
        2: "CORE LAYER",
        3: "DISTRIBUTION / ACCESS LAYER",
        4: "WIRELESS / ENDPOINTS",
    }

    for lyr in range(5):
        chunks = layer_rows.get(lyr)
        if not chunks:
            continue
        band_top = cur_y - 36
        for r_idx, ch in enumerate(chunks):
            count = len(ch)
            usable_w = canvas_w - 2 * margin_x
            step = min(x_gap[lyr], usable_w / max(count, 1)) if count > 1 else 0
            total_row_w = step * (count - 1)
            start_x = canvas_w / 2.0 - total_row_w / 2.0
            for c_idx, n in enumerate(ch):
                n["x"] = start_x + c_idx * step
                n["y"] = cur_y + 28
            cur_y += row_height[lyr]
        layer_bands.append((lyr, band_top, cur_y - 16))
        cur_y += 28

    canvas_h = max(720, int(cur_y + 115))

    def _resolve_node(ref: str) -> dict[str, Any] | None:
        key = (ref or "").strip().lower()
        if key in node_by_key:
            return node_by_key[key]
        short = re.sub(r"\s*\([^)]*\)", "", key).strip()
        if short in node_by_key:
            return node_by_key[short]
        return None

    # Deduplicate valid links
    valid_links: list[dict[str, Any]] = []
    seen_edges: set[tuple[str, str, str, str]] = set()
    for lk in links:
        a = _resolve_node(lk.get("from") or lk.get("device_a") or "")
        b = _resolve_node(lk.get("to") or lk.get("device_b") or "")
        if not a or not b or a["id"] == b["id"]:
            continue
        pa = str(lk.get("port_a") or lk.get("local_port") or "").strip()
        pb = str(lk.get("port_b") or lk.get("remote_port") or "").strip()
        sig = tuple(sorted([(a["id"], pa), (b["id"], pb)]))
        edge_key = (sig[0][0], sig[0][1], sig[1][0], sig[1][1])
        if edge_key in seen_edges:
            continue
        seen_edges.add(edge_key)
        valid_links.append(
            {
                "a": a,
                "b": b,
                "port_a": pa,
                "port_b": pb,
                "label": str(lk.get("label") or lk.get("media") or "").strip(),
                "category": str(lk.get("category") or "").strip(),
            }
        )

    # Assemble SVG
    ts = datetime.now().strftime("%Y-%m-%d %H:%M")
    parts: list[str] = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {canvas_w} {canvas_h}" '
        f'width="{canvas_w}" height="{canvas_h}" font-family="Segoe UI, Arial, Helvetica, sans-serif">',
        ISOMETRIC_DEFS,
        "<style>",
        "  .topo-node { cursor: pointer; transition: opacity .15s ease; }",
        "  .topo-node:hover { opacity: 0.88; }",
        "  .topo-node:hover .node-halo { stroke-opacity: 0.9; }",
        "</style>",
        f'<rect x="0" y="0" width="{canvas_w}" height="{canvas_h}" fill="{pal["bg"]}"/>',
    ]

    # Subtle dot grid
    parts.append(
        f'<pattern id="grid-dots" width="28" height="28" patternUnits="userSpaceOnUse">'
        f'<circle cx="2" cy="2" r="1" fill="{pal["grid"]}"/></pattern>'
        f'<rect x="0" y="0" width="{canvas_w}" height="{canvas_h}" fill="url(#grid-dots)"/>'
    )

    # Layer swimlane bands
    for lyr, top, bot in layer_bands:
        h = max(90, bot - top)
        parts.append(
            f'<rect x="32" y="{top:.1f}" width="{canvas_w - 64}" height="{h:.1f}" '
            f'rx="12" fill="{pal["zone_bg"]}" fill-opacity="0.55" stroke="{pal["zone_border"]}" stroke-width="1"/>'
        )
        parts.append(
            f'<text x="50" y="{top + 20:.1f}" fill="{pal["muted_fg"]}" font-size="10.5" '
            f'font-weight="700" letter-spacing="1.2">{layer_names[lyr]}</text>'
        )

    # Title Banner
    banner_w = min(980, canvas_w - 120)
    bx = (canvas_w - banner_w) / 2
    parts.append(
        f'<rect x="{bx:.1f}" y="22" width="{banner_w}" height="62" rx="10" '
        f'fill="{pal["header_bg"]}" stroke="{pal["header_border"]}" stroke-width="2"/>'
    )
    parts.append(
        f'<text x="{canvas_w/2:.1f}" y="52" fill="{pal["header_fg"]}" font-size="22" '
        f'font-weight="700" text-anchor="middle">{_esc(title)}</text>'
    )
    sub_line = subtitle or f"{len(norm_nodes)} Nodes  |  {len(valid_links)} Links  |  Generated {ts}"
    parts.append(
        f'<text x="{canvas_w/2:.1f}" y="72" fill="#BFDBFE" font-size="11.5" '
        f'font-weight="500" text-anchor="middle">{_esc(sub_line)}</text>'
    )

    # Draw links behind nodes
    for idx, lk in enumerate(valid_links):
        a, b = lk["a"], lk["b"]
        cat = lk["category"].lower()
        if "wan" in cat or "isp" in cat or a["icon"] == "isp-modem" or b["icon"] == "isp-modem":
            color = pal["link_wan"]
            sw = 2.2
            dash = ' stroke-dasharray="6,4"'
        elif a["icon"] == "sw-core" or b["icon"] == "sw-core":
            color = pal["link_core"]
            sw = 2.4
            dash = ""
        elif a["icon"].startswith("aruba-ap") or b["icon"].startswith("aruba-ap"):
            color = pal["link_ap"]
            sw = 1.6
            dash = ""
        else:
            color = pal["link_access"]
            sw = 1.8
            dash = ""

        x1, y1 = a["x"], a["y"] + a["h"] * 0.45
        x2, y2 = b["x"], b["y"] - b["h"] * 0.25
        if a["layer"] > b["layer"]:
            x1, y1 = a["x"], a["y"] - a["h"] * 0.25
            x2, y2 = b["x"], b["y"] + b["h"] * 0.45
        elif a["layer"] == b["layer"]:
            y1, y2 = a["y"] + 8, b["y"] + 8
            mid_y = y1 - 36 - (idx % 3) * 14
            path_d = f"M {x1:.1f},{y1:.1f} L {x1:.1f},{mid_y:.1f} L {x2:.1f},{mid_y:.1f} L {x2:.1f},{y2:.1f}"
            mid_x = (x1 + x2) / 2
            lbl_y = mid_y - 4
        if a["layer"] != b["layer"]:
            mid_y = y1 + (y2 - y1) * (0.42 + (idx % 5) * 0.04)
            path_d = f"M {x1:.1f},{y1:.1f} L {x1:.1f},{mid_y:.1f} L {x2:.1f},{mid_y:.1f} L {x2:.1f},{y2:.1f}"
            mid_x = (x1 + x2) / 2
            lbl_y = mid_y - 5

        parts.append(
            f'<path d="{path_d}" fill="none" stroke="{color}" stroke-width="{sw}" '
            f'stroke-linejoin="round" stroke-linecap="round"{dash}/>'
        )

        port_txt = ""
        if lk["port_a"] and lk["port_b"]:
            port_txt = f"{lk['port_a']} ↔ {lk['port_b']}"
        elif lk["port_a"] or lk["port_b"]:
            port_txt = lk["port_a"] or lk["port_b"]
        badge_txt = port_txt or lk["label"]
        if badge_txt:
            badge_w = max(44, min(220, len(badge_txt) * 5.7 + 12))
            parts.append(
                f'<rect x="{mid_x - badge_w/2:.1f}" y="{lbl_y - 10:.1f}" width="{badge_w:.1f}" height="15" '
                f'rx="4" fill="{pal["pill_bg"]}" stroke="{pal["pill_border"]}" stroke-width="0.9"/>'
            )
            parts.append(
                f'<text x="{mid_x:.1f}" y="{lbl_y + 1:.1f}" fill="{pal["pill_fg"]}" '
                f'font-size="8.8" font-weight="600" text-anchor="middle">{_esc(badge_txt[:34])}</text>'
            )

    # Draw clickable nodes
    for n in norm_nodes:
        ix = n["x"] - n["w"] / 2
        iy = n["y"] - n["h"] / 2
        halo_r = max(n["w"], n["h"]) * 0.62
        parts.append(
            f'<g class="topo-node" data-id="{_esc(n["id"])}" data-ip="{_esc(n["ip"])}" '
            f'data-hostname="{_esc(n["hostname"])}" data-role="{_esc(n["role"])}">'
        )
        parts.append(f'  <title>{_esc(n["hostname"])} ({_esc(n["ip"] or "no IP")}) — Click to inspect</title>')
        parts.append(
            f'  <ellipse class="node-halo" cx="{n["x"]:.1f}" cy="{n["y"]:.1f}" '
            f'rx="{halo_r:.1f}" ry="{n["h"]*0.68:.1f}" fill="none" stroke="{pal["link_core"]}" '
            f'stroke-width="2" stroke-opacity="0"/>'
        )
        parts.append(f'  <use href="#{n["icon"]}" x="{ix:.1f}" y="{iy:.1f}"/>')
        ty = iy + n["h"] + 14
        hn_disp = n["hostname"][:28]
        parts.append(
            f'  <text x="{n["x"]:.1f}" y="{ty:.1f}" fill="{pal["label_fg"]}" font-size="11.5" '
            f'font-weight="700" text-anchor="middle">{_esc(hn_disp)}</text>'
        )
        if n["ip"]:
            parts.append(
                f'  <text x="{n["x"]:.1f}" y="{ty + 14:.1f}" fill="{pal["meta_fg"]}" font-size="10.2" '
                f'font-weight="600" text-anchor="middle">{_esc(n["ip"])}</text>'
            )
            ty += 14
        if n["model"]:
            parts.append(
                f'  <text x="{n["x"]:.1f}" y="{ty + 13:.1f}" fill="{pal["muted_fg"]}" font-size="9.5" '
                f'text-anchor="middle">{_esc(n["model"][:30])}</text>'
            )
        parts.append("</g>")

    # Legend bar at bottom
    ly = canvas_h - 82
    parts.append(
        f'<rect x="32" y="{ly}" width="{canvas_w - 64}" height="58" rx="10" '
        f'fill="{pal["legend_bg"]}" stroke="{pal["legend_border"]}" stroke-width="1.2"/>'
    )
    parts.append(
        f'<text x="52" y="{ly + 22}" fill="{pal["muted_fg"]}" font-size="10" font-weight="700">LEGEND:</text>'
    )
    legend_items = [
        (120, pal["link_wan"], "WAN / ISP Link", True),
        (270, pal["link_core"], "Core Uplink / Trunk", False),
        (440, pal["link_access"], "Switch Interlink", False),
        (600, pal["link_ap"], "Access Point / PoE", False),
    ]
    for lx, col, lbl, dashed in legend_items:
        d_attr = ' stroke-dasharray="5,3"' if dashed else ""
        parts.append(
            f'<line x1="{lx}" y1="{ly+18}" x2="{lx+30}" y2="{ly+18}" stroke="{col}" stroke-width="2.5"{d_attr}/>'
        )
        parts.append(
            f'<text x="{lx+38}" y="{ly+22}" fill="{pal["label_fg"]}" font-size="10.5">{lbl}</text>'
        )
    parts.append(
        f'<text x="52" y="{ly + 43}" fill="{pal["muted_fg"]}" font-size="9.8">'
        f'Tip: Click any device node in NetOps Studio to open Live Switch Inspection. Generated {ts}.</text>'
    )
    parts.append(
        f'<text x="{canvas_w - 52}" y="{ly + 43}" fill="{pal["muted_fg"]}" font-size="9.8" text-anchor="end">'
        f'NetOps Studio Topology Engine</text>'
    )
    parts.append("</svg>")
    return "\n".join(parts)


# ---------------------------------------------------------------------------
# Topology Gallery & Asset Storage (data/topologies/)
# ---------------------------------------------------------------------------
def _load_meta() -> list[dict[str, Any]]:
    ensure_dirs()
    if not META_FILE.is_file():
        return []
    try:
        data = json.loads(META_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def _save_meta(items: list[dict[str, Any]]) -> None:
    ensure_dirs()
    tmp = META_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(META_FILE)


def list_topologies() -> list[dict[str, Any]]:
    with _LOCK:
        items = _load_meta()
        valid = []
        for it in items:
            fpath = TOPOLOGIES_DIR / it.get("filename", "")
            if fpath.is_file():
                valid.append(
                    {
                        **it,
                        "size": fpath.stat().st_size,
                        "url": f"/api/topologies/file?id={it['id']}",
                    }
                )
        valid.sort(key=lambda x: x.get("created_at", ""), reverse=True)
        return valid


def get_topology_file(topo_id: str) -> tuple[Path, str, str]:
    tid = (topo_id or "").strip()
    if not tid:
        raise ValueError("Topology id is required.")
    with _LOCK:
        items = _load_meta()
        rec = next((i for i in items if i.get("id") == tid), None)
        if not rec:
            raise FileNotFoundError(f"Topology not found: {tid}")
        target = (TOPOLOGIES_DIR / rec["filename"]).resolve()
        if not str(target).startswith(str(TOPOLOGIES_DIR.resolve())) or not target.is_file():
            raise FileNotFoundError(f"Topology file missing: {rec['filename']}")
        ext = target.suffix.lower()
        ctype = {
            ".svg": "image/svg+xml; charset=utf-8",
            ".png": "image/png",
            ".jpg": "image/jpeg",
            ".jpeg": "image/jpeg",
            ".webp": "image/webp",
        }.get(ext, "application/octet-stream")
        return target, ctype, rec["filename"]


def save_generated_topology(
    title: str,
    svg_text: str,
    site_code: str = "",
    source: str = "generated",
    node_count: int = 0,
    link_count: int = 0,
    theme: str = "light",
) -> dict[str, Any]:
    ensure_dirs()
    tid = f"topo_{uuid.uuid4().hex[:8]}"
    safe_slug = re.sub(r"[^A-Za-z0-9_-]+", "_", title or site_code or "topology").strip("_")[:48]
    fname = f"{safe_slug}_{tid}.svg"
    (TOPOLOGIES_DIR / fname).write_text(svg_text, encoding="utf-8")
    rec = {
        "id": tid,
        "title": title or safe_slug,
        "site_code": (site_code or "").upper(),
        "filename": fname,
        "format": "svg",
        "source": source,
        "theme": theme,
        "node_count": node_count,
        "link_count": link_count,
        "created_at": datetime.now().isoformat(timespec="seconds"),
    }
    with _LOCK:
        items = _load_meta()
        items.insert(0, rec)
        _save_meta(items)
    return {**rec, "url": f"/api/topologies/file?id={tid}"}


def upload_topology_asset(
    filename: str,
    content_b64: str,
    title: str = "",
    site_code: str = "",
) -> dict[str, Any]:
    ensure_dirs()
    raw_name = Path(filename or "").name
    ext = Path(raw_name).suffix.lower()
    if ext not in (".svg", ".png", ".jpg", ".jpeg", ".webp"):
        raise ValueError("Allowed topology formats: .svg, .png, .jpg, .jpeg, .webp")
    data = base64.b64decode(content_b64)
    if len(data) > 25 * 1024 * 1024:
        raise ValueError("File exceeds 25MB limit.")
    tid = f"topo_{uuid.uuid4().hex[:8]}"
    safe_stem = re.sub(r"[^A-Za-z0-9_-]+", "_", Path(raw_name).stem).strip("_")[:48] or "diagram"
    stored_name = f"{safe_stem}_{tid}{ext}"
    (TOPOLOGIES_DIR / stored_name).write_bytes(data)
    rec = {
        "id": tid,
        "title": (title or Path(raw_name).stem.replace("_", " ")).strip(),
        "site_code": (site_code or "").upper(),
        "filename": stored_name,
        "format": ext.lstrip("."),
        "source": "upload",
        "theme": "custom",
        "node_count": 0,
        "link_count": 0,
        "created_at": datetime.now().isoformat(timespec="seconds"),
    }
    with _LOCK:
        items = _load_meta()
        items.insert(0, rec)
        _save_meta(items)
    return {**rec, "url": f"/api/topologies/file?id={tid}"}


def delete_topology(topo_id: str) -> list[dict[str, Any]]:
    tid = (topo_id or "").strip()
    if not tid:
        raise ValueError("Topology id is required.")
    with _LOCK:
        items = _load_meta()
        kept = []
        removed = False
        for it in items:
            if it.get("id") == tid:
                fpath = (TOPOLOGIES_DIR / it.get("filename", "")).resolve()
                if str(fpath).startswith(str(TOPOLOGIES_DIR.resolve())) and fpath.is_file():
                    try:
                        fpath.unlink()
                    except OSError:
                        pass
                removed = True
            else:
                kept.append(it)
        if not removed:
            raise ValueError(f"Topology not found: {tid}")
        _save_meta(kept)
    return list_topologies()
