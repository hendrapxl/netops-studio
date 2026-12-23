"""Isometric SVG topology engine and gallery asset manager.

Embeds reusable 3D isometric network icon symbols (core/access/PoE/CCTV switches,
SD-WAN, ISP modem, cloud WAN, router, firewall, VPN gateway, load balancer, WLC,
server, AP active/offline, CCTV camera, PC workstation, IP phone, printer, generic
endpoint) directly into each generated SVG so exported files stay crisp, standalone,
and offline-friendly.
"""

from __future__ import annotations

import base64
import html
import io
import json
import re
import threading
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from storage import TOPOLOGIES_DIR, ensure_dirs

_LOCK = threading.RLock()
META_FILE = TOPOLOGIES_DIR / "meta.json"

# Reusable SVG <defs> symbols — 20 standalone isometric icons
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
      <text x="24" y="27" fill="#64748B" font-size="8.2" font-weight="700" text-anchor="middle">Wi-Fi AP</text>
      <circle cx="14" cy="35" r="1.8" fill="#22C55E"/>
      <circle cx="20" cy="35" r="1.8" fill="#22C55E"/>
    </g>

    <g id="aruba-ap-off">
      <rect x="2" y="2" width="44" height="44" rx="9" fill="#F8FAFC" stroke="#94A3B8" stroke-width="1.5" stroke-dasharray="4,3"/>
      <text x="24" y="27" fill="#94A3B8" font-size="8" font-weight="700" text-anchor="middle">AP OFF</text>
      <circle cx="14" cy="35" r="1.8" fill="#94A3B8"/>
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

    <g id="cctv-cam" filter="url(#ap-shadow)">
      <rect x="4" y="28" width="10" height="12" rx="2" fill="#475569" stroke="#1E293B" stroke-width="1"/>
      <line x1="14" y1="33" x2="21" y2="27" stroke="#64748B" stroke-width="4" stroke-linecap="round"/>
      <polygon points="14,17 42,8 49,21 21,30" fill="#F8FAFC" stroke="#334155" stroke-width="1.2"/>
      <polygon points="14,17 21,30 16,32 9,19" fill="#CBD5E1" stroke="#334155" stroke-width="1.1"/>
      <ellipse cx="45.5" cy="14.5" rx="4.5" ry="7.2" transform="rotate(-22 45.5 14.5)" fill="#0F172A" stroke="#334155" stroke-width="1"/>
      <circle cx="46" cy="14" r="2.6" fill="#38BDF8"/>
      <circle cx="26" cy="17" r="1.8" fill="#EF4444"/>
      <text x="27" y="42" fill="#475569" font-size="6.8" font-weight="700" text-anchor="middle">CCTV</text>
    </g>

    <g id="pc-workstation" filter="url(#ap-shadow)">
      <rect x="6" y="4" width="44" height="28" rx="3" fill="#1E293B" stroke="#0F172A" stroke-width="1.3"/>
      <rect x="9" y="7" width="38" height="22" rx="1.5" fill="#0EA5E9"/>
      <rect x="12" y="10" width="16" height="4" rx="1" fill="#E0F2FE" fill-opacity="0.85"/>
      <rect x="12" y="16" width="24" height="3" rx="1" fill="#BAE6FD" fill-opacity="0.7"/>
      <rect x="23" y="32" width="10" height="6" fill="#475569"/>
      <polygon points="12,38 44,38 49,44 7,44" fill="#64748B" stroke="#334155" stroke-width="1"/>
      <circle cx="28" cy="29.5" r="0.9" fill="#4ADE80"/>
    </g>

    <g id="ip-phone" filter="url(#ap-shadow)">
      <polygon points="10,20 44,20 48,40 6,40" fill="#1E293B" stroke="#0F172A" stroke-width="1.2"/>
      <rect x="19" y="23" width="21" height="10" rx="1.5" fill="#38BDF8"/>
      <rect x="8" y="8" width="36" height="10" rx="4" fill="#334155" stroke="#0F172A" stroke-width="1.2"/>
      <circle cx="22" cy="36" r="1.2" fill="#94A3B8"/>
      <circle cx="27" cy="36" r="1.2" fill="#94A3B8"/>
      <circle cx="32" cy="36" r="1.2" fill="#94A3B8"/>
      <circle cx="37" cy="36" r="1.2" fill="#4ADE80"/>
    </g>

    <g id="printer-box" filter="url(#ap-shadow)">
      <rect x="15" y="4" width="26" height="11" rx="1" fill="#FFFFFF" stroke="#64748B" stroke-width="1"/>
      <polygon points="6,19 50,19 54,13 10,13" fill="#CBD5E1" stroke="#475569" stroke-width="1.1"/>
      <rect x="6" y="19" width="44" height="19" rx="2" fill="#475569" stroke="#1E293B" stroke-width="1.2"/>
      <rect x="14" y="28" width="28" height="12" rx="1" fill="#F8FAFC" stroke="#334155" stroke-width="1"/>
      <line x1="18" y1="32" x2="36" y2="32" stroke="#94A3B8" stroke-width="1.2"/>
      <line x1="18" y1="35" x2="32" y2="35" stroke="#94A3B8" stroke-width="1.2"/>
      <circle cx="43" cy="23.5" r="1.8" fill="#22C55E"/>
    </g>

    <g id="endpoint-generic" filter="url(#ap-shadow)">
      <rect x="8" y="8" width="36" height="28" rx="6" fill="#E2E8F0" stroke="#475569" stroke-width="1.3"/>
      <rect x="14" y="14" width="24" height="16" rx="3" fill="#334155"/>
      <circle cx="26" cy="22" r="4" fill="#38BDF8"/>
      <circle cx="38" cy="31" r="1.6" fill="#22C55E"/>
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
    "cctv-cam": {"label": "CCTV / IP Camera", "w": 54, "h": 46, "layer": 4, "category": "Security"},
    "pc-workstation": {"label": "PC / Workstation", "w": 56, "h": 48, "layer": 4, "category": "Endpoint"},
    "ip-phone": {"label": "IP Phone (VoIP)", "w": 52, "h": 46, "layer": 4, "category": "Voice"},
    "printer-box": {"label": "Network Printer", "w": 56, "h": 46, "layer": 4, "category": "Endpoint"},
    "endpoint-generic": {"label": "Generic Endpoint / IoT", "w": 52, "h": 44, "layer": 4, "category": "Endpoint"},
}

ENDPOINT_ICONS = {"aruba-ap", "aruba-ap-off", "cctv-cam", "pc-workstation", "ip-phone", "printer-box", "endpoint-generic"}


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
    if any(k in blob for k in ("hikvision", "dahua", "axis", "uniview", "ip camera", "cctv cam")):
        return "cctv-cam"
    if any(k in blob for k in ("yealink", "polycom", "grandstream", "ip phone", "voip")):
        return "ip-phone"
    if any(k in blob for k in ("printer", "epson", "zebra", "canon", "brother", "ricoh", "kyocera")):
        return "printer-box"
    if any(k in blob for k in ("workstation", "desktop", "laptop", "pc-")):
        return "pc-workstation"
    if any(k in blob for k in ("access point", "air-", "uap", "unifi", "ruckus", "eap", "c91", "ap-", "wifi ap")):
        return "aruba-ap-off" if "off" in str(node.get("status", "")).lower() else "aruba-ap"
    if "core" in blob or "l3" in blob or "6300" in blob or "3850" in blob or "9300" in blob:
        return "sw-core"
    if "instant on" in blob or "1930" in blob:
        return "sw-instanton"
    if "cctv" in blob or "nvr" in blob:
        return "sw-cctv"
    if "server" in blob and "accs" not in blob and "switch" not in blob and "ws-c" not in blob:
        return "server-box"
    if re.search(r"\bap\d*\b", blob):
        return "aruba-ap-off" if "off" in str(node.get("status", "")).lower() else "aruba-ap"
    return "sw-l2"


def _esc(val: Any) -> str:
    return html.escape(str(val or ""), quote=True)


def _port_sort_key(port_str: str) -> tuple[Any, ...]:
    toks = re.split(r"(\d+)", str(port_str or "").lower())
    return tuple((0, int(t)) if t.isdigit() else (1, t) for t in toks if t)


def _is_mac_like(s: str) -> bool:
    t = str(s or "").strip().lower()
    if not t:
        return False
    if re.fullmatch(r"[0-9a-f]{4}\.[0-9a-f]{4}\.[0-9a-f]{4}", t):
        return True
    if re.fullmatch(r"([0-9a-f]{2}[:\-]){5}[0-9a-f]{2}", t):
        return True
    return bool(re.fullmatch(r"[0-9a-f]{12}", t))


def _boxes_overlap(a: tuple[float, float, float, float], b: tuple[float, float, float, float], pad: float = 4.0) -> bool:
    return not (a[2] + pad <= b[0] or a[0] >= b[2] + pad or a[3] + pad <= b[1] or a[1] >= b[3] + pad)


def _place_badge(
    cx: float,
    cy: float,
    bw: float,
    bh: float,
    occupied: list[tuple[float, float, float, float]],
    canvas_w: float,
    canvas_h: float,
    max_y: float | None = None,
) -> tuple[float, float]:
    """Find a non-overlapping rectangle center near (cx, cy) with 4px clearance."""
    min_x = 42.0 + bw / 2.0
    max_x = max(min_x, canvas_w - 42.0 - bw / 2.0)
    min_y = 98.0 + bh / 2.0
    lim_y = (max_y if max_y is not None else canvas_h - 92.0) - bh / 2.0
    clamp = lambda x, y: (max(min_x, min(max_x, x)), max(min_y, min(lim_y, y)))

    candidates: list[tuple[float, float]] = [(0, 0)]
    for dy in (18, -18, 36, -36, 54, -54, 72, -72):
        candidates.append((0, dy))
    for step_x in (42, -42, 84, -84, 126, -126, 168, -168):
        for dy in (0, 18, -18, 36, -36):
            candidates.append((step_x, dy))

    for dx, dy in candidates:
        tx, ty = clamp(cx + dx, cy + dy)
        box = (tx - bw / 2.0, ty - bh / 2.0, tx + bw / 2.0, ty + bh / 2.0)
        if not any(_boxes_overlap(box, ob, pad=4.0) for ob in occupied):
            occupied.append(box)
            return tx, ty

    tx, ty = clamp(cx, cy)
    occupied.append((tx - bw / 2.0, ty - bh / 2.0, tx + bw / 2.0, ty + bh / 2.0))
    return tx, ty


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
            "card_bg": "#111C33",
            "card_border": "#243659",
            "pill_bg": "#0F172A",
            "pill_border": "#334155",
            "pill_fg": "#CBD5E1",
            "poe_bg": "#451A03",
            "poe_border": "#F59E0B",
            "poe_fg": "#FCD34D",
            "legend_bg": "#111C33",
            "legend_border": "#1E293B",
            "link_core": "#60A5FA",
            "link_wan": "#F87171",
            "link_access": "#64748B",
            "link_ap": "#2DD4BF",
            "link_poe": "#F59E0B",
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
            "card_bg": "#F8FAFC",
            "card_border": "#CBD5E1",
            "pill_bg": "#FFFFFF",
            "pill_border": "#CBD5E1",
            "pill_fg": "#334155",
            "poe_bg": "#FFFBEB",
            "poe_border": "#D97706",
            "poe_fg": "#B45309",
            "legend_bg": "#F8FAFC",
            "legend_border": "#E2E8F0",
            "link_core": "#2563EB",
            "link_wan": "#DC2626",
            "link_access": "#475569",
            "link_ap": "#0D9488",
            "link_poe": "#D97706",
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
            "ios": str(raw.get("ios") or raw.get("os") or "").strip(),
            "sn": str(raw.get("sn") or "").strip(),
            "role": str(raw.get("role") or "").strip(),
            "vendor": str(raw.get("vendor") or "").strip(),
            "mac": str(raw.get("mac") or "").strip(),
            "ports_summary": str(raw.get("ports_summary") or "").strip(),
            "poe_summary": str(raw.get("poe_summary") or "").strip(),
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
                "model": "Import devices or run live discovery",
                "ios": "",
                "sn": "",
                "role": "",
                "vendor": "",
                "mac": "",
                "ports_summary": "",
                "poe_summary": "",
                "icon": "sw-l2",
                "w": 82,
                "h": 48,
                "layer": 2,
                "x": 500.0,
                "y": 300.0,
            }
        )

    def _resolve_node(ref: str) -> dict[str, Any] | None:
        key = (ref or "").strip().lower()
        if key in node_by_key:
            return node_by_key[key]
        short = re.sub(r"\s*\([^)]*\)", "", key).strip()
        if short in node_by_key:
            return node_by_key[short]
        return None

    # Resolve & deduplicate links BEFORE layout so Layer-4 endpoints sort cleanly by (parent, port)
    valid_links: list[dict[str, Any]] = []
    seen_edges: set[tuple[str, str, str, str]] = set()
    poe_link_count = 0
    parent_info: dict[str, tuple[str, str]] = {}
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
        poe_w = str(lk.get("poe_watts") or "").strip()
        has_poe = False
        try:
            has_poe = float(poe_w) > 0
        except ValueError:
            has_poe = False
        if has_poe:
            poe_link_count += 1
        valid_links.append(
            {
                "a": a,
                "b": b,
                "port_a": pa,
                "port_b": pb,
                "label": str(lk.get("label") or lk.get("media") or "").strip(),
                "category": str(lk.get("category") or "").strip(),
                "vlan": str(lk.get("vlan") or "").strip(),
                "poe_watts": poe_w if has_poe else "",
            }
        )
        if b["layer"] == 4 and a["layer"] < 4:
            parent_info.setdefault(b["id"], (a["hostname"], pa))
        elif a["layer"] == 4 and b["layer"] < 4:
            parent_info.setdefault(a["id"], (b["hostname"], pb))

    # Group nodes into 5 layers; sort endpoints cleanly by (parent_switch, natural_port, hostname)
    layers: dict[int, list[dict[str, Any]]] = {i: [] for i in range(5)}
    for n in norm_nodes:
        layers[n["layer"]].append(n)
    layers[4].sort(
        key=lambda n: (
            parent_info.get(n["id"], ("zzz", ""))[0].lower(),
            _port_sort_key(parent_info.get(n["id"], ("zzz", ""))[1]),
            n["hostname"].lower(),
        )
    )

    max_per_row = {0: 8, 1: 6, 2: 5, 3: 6, 4: 10}
    x_gap = {0: 220, 1: 280, 2: 300, 3: 295, 4: 205}
    row_height = {0: 170, 1: 205, 2: 245, 3: 255, 4: 220}

    layer_rows: dict[int, list[list[dict[str, Any]]]] = {}
    max_canvas_w = 1520
    for lyr in range(5):
        items = layers[lyr]
        if not items:
            continue
        cap = max_per_row[lyr]
        chunks = [items[i : i + cap] for i in range(0, len(items), cap)]
        layer_rows[lyr] = chunks
        for ch in chunks:
            w_needed = len(ch) * x_gap[lyr] + 400
            if w_needed > max_canvas_w:
                max_canvas_w = w_needed

    canvas_w = max(1520, min(5600, max_canvas_w))
    margin_x = 190
    cur_y = 148
    layer_bands: list[tuple[int, float, float]] = []
    band_top_map: dict[int, float] = {}

    layer_names = {
        0: "WAN / ISP LAYER",
        1: "EDGE / ROUTER / SD-WAN / SECURITY",
        2: "CORE LAYER",
        3: "DISTRIBUTION / ACCESS SWITCH LAYER",
        4: "WIRELESS AP / CCTV / PC / ENDPOINTS",
    }

    for lyr in range(5):
        chunks = layer_rows.get(lyr)
        if not chunks:
            continue
        band_top = cur_y - 36
        band_top_map[lyr] = band_top
        for r_idx, ch in enumerate(chunks):
            count = len(ch)
            usable_w = canvas_w - 2 * margin_x
            step = min(x_gap[lyr], usable_w / max(count, 1)) if count > 1 else 0
            total_row_w = step * (count - 1)
            start_x = canvas_w / 2.0 - total_row_w / 2.0
            for c_idx, n in enumerate(ch):
                n["x"] = start_x + c_idx * step
                n["y"] = cur_y + (56 if lyr == 4 else 28)
                n["row_idx"] = r_idx
                n["band_top"] = band_top
            cur_y += row_height[lyr]
        layer_bands.append((lyr, band_top, cur_y - 12))
        cur_y += 46

    canvas_h = max(860, int(cur_y + 135))
    ly = canvas_h - 82

    # Pre-compute exact node card/label boxes for badge collision avoidance
    occupied_boxes: list[tuple[float, float, float, float]] = []
    node_card_meta: dict[str, dict[str, Any]] = {}
    for n in norm_nodes:
        ix = n["x"] - n["w"] / 2.0
        iy = n["y"] - n["h"] / 2.0
        is_endpoint = n["icon"] in ENDPOINT_ICONS
        has_card = (not is_endpoint) and bool(n["model"] or n["ios"] or n["sn"] or n["poe_summary"] or n["ports_summary"])
        if has_card:
            lines_card: list[tuple[str, str, str, str]] = []
            lines_card.append((n["hostname"][:28], pal["label_fg"], "11", "700"))
            if n["ip"]:
                lines_card.append((n["ip"], pal["meta_fg"], "9.8", "600"))
            hw_line = " | ".join(x for x in (n["model"][:20], n["ios"][:16]) if x)
            if hw_line:
                lines_card.append((hw_line, pal["muted_fg"], "8.8", "500"))
            if n["sn"]:
                lines_card.append((f"S/N: {n['sn'][:22]}", pal["muted_fg"], "8.5", "400"))
            stat_line = " · ".join(x for x in (n["ports_summary"], n["poe_summary"]) if x)
            if stat_line:
                stat_col = pal["poe_fg"] if "W" in stat_line else pal["meta_fg"]
                lines_card.append((stat_line[:36], stat_col, "8.6", "700"))
            card_w = max(168, min(250, max(len(t) for t, *_ in lines_card) * 5.6 + 20))
            card_h = 10 + len(lines_card) * 12.5
            cx = max(42.0, min(canvas_w - 42.0 - card_w, n["x"] - card_w / 2.0))
            cy = iy + n["h"] + 4
            bot_y = cy + card_h
            bx0 = min(ix, cx)
            bx1 = max(ix + n["w"], cx + card_w)
            node_card_meta[n["id"]] = {
                "has_card": True,
                "lines_card": lines_card,
                "card_w": card_w,
                "card_h": card_h,
                "cx": cx,
                "cy": cy,
                "bot_y": bot_y,
            }
            occupied_boxes.append((bx0 - 4, iy - 4, bx1 + 4, bot_y + 4))
        else:
            lbl_h = 13 + (12.5 if (n["ip"] or n["mac"]) else 0) + (11.5 if (n["vendor"] or n["model"]) else 0) + 6
            bot_y = iy + n["h"] + lbl_h
            lbl_hw = 78.0
            node_card_meta[n["id"]] = {"has_card": False, "bot_y": bot_y}
            occupied_boxes.append((n["x"] - lbl_hw, iy - 4, n["x"] + lbl_hw, bot_y + 4))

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
        f'<pattern id="grid-dots" width="28" height="28" patternUnits="userSpaceOnUse">'
        f'<circle cx="2" cy="2" r="1" fill="{pal["grid"]}"/></pattern>'
        f'<rect x="0" y="0" width="{canvas_w}" height="{canvas_h}" fill="url(#grid-dots)"/>',
    ]

    for lyr, top, bot in layer_bands:
        h = max(100, bot - top)
        parts.append(
            f'<rect x="32" y="{top:.1f}" width="{canvas_w - 64}" height="{h:.1f}" '
            f'rx="12" fill="{pal["zone_bg"]}" fill-opacity="0.55" stroke="{pal["zone_border"]}" stroke-width="1"/>'
        )
        parts.append(
            f'<text x="50" y="{top + 20:.1f}" fill="{pal["muted_fg"]}" font-size="10.5" '
            f'font-weight="700" letter-spacing="1.2">{layer_names[lyr]}</text>'
        )

    banner_w = min(1040, canvas_w - 120)
    bx = (canvas_w - banner_w) / 2
    parts.append(
        f'<rect x="{bx:.1f}" y="22" width="{banner_w}" height="62" rx="10" '
        f'fill="{pal["header_bg"]}" stroke="{pal["header_border"]}" stroke-width="2"/>'
    )
    parts.append(
        f'<text x="{canvas_w/2:.1f}" y="52" fill="{pal["header_fg"]}" font-size="22" '
        f'font-weight="700" text-anchor="middle">{_esc(title)}</text>'
    )
    poe_hdr = f"  |  {poe_link_count} PoE Links" if poe_link_count else ""
    sub_line = subtitle or f"{len(norm_nodes)} Nodes  |  {len(valid_links)} Links{poe_hdr}  |  Generated {ts}"
    parts.append(
        f'<text x="{canvas_w/2:.1f}" y="72" fill="#BFDBFE" font-size="11.5" '
        f'font-weight="500" text-anchor="middle">{_esc(sub_line)}</text>'
    )

    # Split into 3 ordered SVG layers: links -> nodes -> badges (no wire ever crosses text!)
    link_elems: list[str] = []
    badge_elems: list[str] = []

    def _link_style(a: dict[str, Any], b: dict[str, Any], cat: str, has_poe: bool) -> tuple[str, float, str]:
        if has_poe:
            return pal["link_poe"], 2.1, ""
        if "wan" in cat or "isp" in cat or a["icon"] == "isp-modem" or b["icon"] == "isp-modem":
            return pal["link_wan"], 2.2, ' stroke-dasharray="6,4"'
        if a["icon"] == "sw-core" or b["icon"] == "sw-core":
            return pal["link_core"], 2.4, ""
        if a["icon"] in ENDPOINT_ICONS or b["icon"] in ENDPOINT_ICONS:
            return pal["link_ap"], 1.6, ""
        return pal["link_access"], 1.8, ""

    def _format_badge(lk: dict[str, Any], is_endpoint_link: bool) -> str:
        pa, pb = lk["port_a"], lk["port_b"]
        has_poe = bool(lk["poe_watts"])
        # Strip raw MAC addresses or dummy "eth0" from endpoint badges to keep pills clean
        show_pb = bool(pb) and not _is_mac_like(pb) and not (is_endpoint_link and pb.lower() == "eth0")
        badge_parts = []
        if pa and show_pb:
            badge_parts.append(f"{pa}↔{pb}")
        elif pa or (pb and not _is_mac_like(pb)):
            badge_parts.append(pa or pb)
        if lk["vlan"] and lk["vlan"] not in ("-", "trunk"):
            badge_parts.append(f"V{lk['vlan']}")
        if has_poe:
            badge_parts.append(f"⚡{lk['poe_watts']}W")
        return " · ".join(badge_parts) if badge_parts else lk["label"]

    def _emit_badge(cx: float, cy: float, txt: str, has_poe: bool, max_w: float) -> None:
        if not txt:
            return
        shown = txt[:30]
        bw = max(44.0, min(max_w, len(shown) * 5.4 + 14.0))
        bh = 16.0
        tx, ty = _place_badge(cx, cy, bw, bh, occupied_boxes, canvas_w, canvas_h, max_y=ly - 6.0)
        b_bg = pal["poe_bg"] if has_poe else pal["pill_bg"]
        b_bd = pal["poe_border"] if has_poe else pal["pill_border"]
        b_fg = pal["poe_fg"] if has_poe else pal["pill_fg"]
        badge_elems.append(
            f'  <rect x="{tx - bw/2:.1f}" y="{ty - bh/2:.1f}" width="{bw:.1f}" height="{bh:.1f}" '
            f'rx="4" fill="{b_bg}" stroke="{b_bd}" stroke-width="1"/>'
        )
        badge_elems.append(
            f'  <text x="{tx:.1f}" y="{ty + 3.2:.1f}" fill="{b_fg}" '
            f'font-size="8.4" font-weight="700" text-anchor="middle">{_esc(shown)}</text>'
        )

    # Separate endpoint links (Layer <4 <-> Layer 4) from infra links (Layers 0-3)
    ep_links: list[dict[str, Any]] = []
    infra_links: list[dict[str, Any]] = []
    for lk in valid_links:
        a, b = lk["a"], lk["b"]
        if (a["layer"] == 4 and b["layer"] < 4) or (b["layer"] == 4 and a["layer"] < 4):
            parent, child = (a, b) if a["layer"] < b["layer"] else (b, a)
            pa, pb = (lk["port_a"], lk["port_b"]) if a is parent else (lk["port_b"], lk["port_a"])
            ep_links.append({**lk, "parent": parent, "child": child, "port_a": pa, "port_b": pb})
        else:
            infra_links.append(lk)

    # 1) Infra links (Layers 0-3)
    pending_infra_badges: list[tuple[float, float, str, bool]] = []
    for idx, lk in enumerate(infra_links):
        a, b = lk["a"], lk["b"]
        has_poe = bool(lk["poe_watts"])
        color, sw, dash = _link_style(a, b, lk["category"].lower(), has_poe)
        a_bot = node_card_meta[a["id"]]["bot_y"] + 4
        b_bot = node_card_meta[b["id"]]["bot_y"] + 4
        a_top = a["y"] - a["h"] * 0.42
        b_top = b["y"] - b["h"] * 0.42

        if a["layer"] == b["layer"]:
            x1, y1 = a["x"], a_top
            x2, y2 = b["x"], b_top
            lane_y = min(y1, y2) - 24 - (idx % 4) * 18
            path_d = f"M {x1:.1f},{y1:.1f} L {x1:.1f},{lane_y:.1f} L {x2:.1f},{lane_y:.1f} L {x2:.1f},{y2:.1f}"
            mid_x, mid_y = (x1 + x2) / 2.0, lane_y
        else:
            hi, lo = (a, b) if a["layer"] < b["layer"] else (b, a)
            x1, y1 = hi["x"], node_card_meta[hi["id"]]["bot_y"] + 3
            x2, y2 = lo["x"], lo["y"] - lo["h"] * 0.42
            gap = max(24.0, y2 - y1)
            mid_y = y1 + gap * (0.34 + (idx % 5) * 0.08)
            path_d = f"M {x1:.1f},{y1:.1f} L {x1:.1f},{mid_y:.1f} L {x2:.1f},{mid_y:.1f} L {x2:.1f},{y2:.1f}"
            mid_x = (x1 + x2) / 2.0

        link_elems.append(
            f'  <path d="{path_d}" fill="none" stroke="{color}" stroke-width="{sw}" '
            f'stroke-linejoin="round" stroke-linecap="round"{dash}/>'
        )
        pending_infra_badges.append((mid_x, mid_y, _format_badge(lk, is_endpoint_link=False), has_poe))

    # 2) Clean zero-crossing trunk/bus routing for Layer-4 endpoints
    ep_groups: dict[tuple[str, int], list[dict[str, Any]]] = {}
    for lk in ep_links:
        key = (lk["parent"]["id"], lk["child"].get("row_idx", 0))
        ep_groups.setdefault(key, []).append(lk)

    l4_band_top = band_top_map.get(4, 500.0)
    left_side_slot = 0
    right_side_slot = 0
    row0_bus_slot = 0
    pending_ep_badges: list[tuple[float, float, str, bool]] = []

    for (_pid, r_idx), grp in ep_groups.items():
        grp.sort(key=lambda x: x["child"]["x"])
        parent = grp[0]["parent"]
        p_bot = node_card_meta[parent["id"]]["bot_y"] + 3
        p_x = parent["x"]

        if r_idx == 0:
            bus_y = min(l4_band_top + 16.0 + (row0_bus_slot % 6) * 8.0, grp[0]["child"]["y"] - grp[0]["child"]["h"] / 2.0 - 38.0)
            row0_bus_slot += 1
            for lk in grp:
                ch = lk["child"]
                has_poe = bool(lk["poe_watts"])
                color, sw, dash = _link_style(parent, ch, lk["category"].lower(), has_poe)
                cx = ch["x"]
                cy_top = ch["y"] - ch["h"] / 2.0 - 3.0
                path_d = f"M {p_x:.1f},{p_bot:.1f} L {p_x:.1f},{bus_y:.1f} L {cx:.1f},{bus_y:.1f} L {cx:.1f},{cy_top:.1f}"
                link_elems.append(
                    f'  <path d="{path_d}" fill="none" stroke="{color}" stroke-width="{sw}" '
                    f'stroke-linejoin="round" stroke-linecap="round"{dash}/>'
                )
                pending_ep_badges.append((cx, cy_top - 16.0, _format_badge(lk, is_endpoint_link=True), has_poe))
        else:
            # Route deep rows along empty LEFT/RIGHT outer corridor so wires NEVER slice through Row 0 icons
            use_left = p_x <= canvas_w / 2.0
            if use_left:
                side_x = 56.0 + (left_side_slot % 5) * 11.0
                left_side_slot += 1
            else:
                side_x = canvas_w - 56.0 - (right_side_slot % 5) * 11.0
                right_side_slot += 1
            upper_y = p_bot + 16.0 + ((left_side_slot + right_side_slot) % 5) * 7.0
            gutter_base = grp[0]["child"]["y"] - grp[0]["child"]["h"] / 2.0 - 38.0
            for j, lk in enumerate(grp):
                ch = lk["child"]
                has_poe = bool(lk["poe_watts"])
                color, sw, dash = _link_style(parent, ch, lk["category"].lower(), has_poe)
                cx = ch["x"]
                cy_top = ch["y"] - ch["h"] / 2.0 - 3.0
                gy = gutter_base - (j % 3) * 5.0
                path_d = (
                    f"M {p_x:.1f},{p_bot:.1f} L {p_x:.1f},{upper_y:.1f} "
                    f"L {side_x:.1f},{upper_y:.1f} L {side_x:.1f},{gy:.1f} "
                    f"L {cx:.1f},{gy:.1f} L {cx:.1f},{cy_top:.1f}"
                )
                link_elems.append(
                    f'  <path d="{path_d}" fill="none" stroke="{color}" stroke-width="{sw}" '
                    f'stroke-linejoin="round" stroke-linecap="round"{dash}/>'
                )
                pending_ep_badges.append((cx, cy_top - 16.0, _format_badge(lk, is_endpoint_link=True), has_poe))

    # Emit links layer FIRST (behind everything)
    parts.append('<g id="layer-links">')
    parts.extend(link_elems)
    parts.append("</g>")

    # Emit nodes layer SECOND
    parts.append('<g id="layer-nodes">')
    for n in norm_nodes:
        ix = n["x"] - n["w"] / 2
        iy = n["y"] - n["h"] / 2
        halo_r = max(n["w"], n["h"]) * 0.62
        cm = node_card_meta[n["id"]]

        tip_lines = [f"{n['hostname']} ({n['ip'] or 'no IP'})"]
        if n["model"]:
            tip_lines.append(f"Model: {n['model']}")
        if n["ios"]:
            tip_lines.append(f"OS: {n['ios']}")
        if n["sn"]:
            tip_lines.append(f"S/N: {n['sn']}")
        if n["poe_summary"]:
            tip_lines.append(n["poe_summary"])
        if n["vendor"]:
            tip_lines.append(f"Vendor: {n['vendor']}")
        if n["mac"]:
            tip_lines.append(f"MAC: {n['mac']}")

        parts.append(
            f'  <g class="topo-node" data-id="{_esc(n["id"])}" data-ip="{_esc(n["ip"])}" '
            f'data-hostname="{_esc(n["hostname"])}" data-role="{_esc(n["role"])}">'
        )
        parts.append(f'    <title>{_esc(" | ".join(tip_lines))} — Click to inspect</title>')
        parts.append(
            f'    <ellipse class="node-halo" cx="{n["x"]:.1f}" cy="{n["y"]:.1f}" '
            f'rx="{halo_r:.1f}" ry="{n["h"]*0.68:.1f}" fill="none" stroke="{pal["link_core"]}" '
            f'stroke-width="2" stroke-opacity="0"/>'
        )
        parts.append(f'    <use href="#{n["icon"]}" x="{ix:.1f}" y="{iy:.1f}"/>')

        if cm.get("has_card"):
            card_w = cm["card_w"]
            card_h = cm["card_h"]
            cx = cm["cx"]
            cy = cm["cy"]
            tx = cx + card_w / 2.0
            parts.append(
                f'    <rect x="{cx:.1f}" y="{cy:.1f}" width="{card_w:.1f}" height="{card_h:.1f}" '
                f'rx="6" fill="{pal["card_bg"]}" stroke="{pal["card_border"]}" stroke-width="1"/>'
            )
            ty = cy + 13
            for txt_l, col_l, fs_l, fw_l in cm["lines_card"]:
                parts.append(
                    f'    <text x="{tx:.1f}" y="{ty:.1f}" fill="{col_l}" font-size="{fs_l}" '
                    f'font-weight="{fw_l}" text-anchor="middle">{_esc(txt_l)}</text>'
                )
                ty += 12.5
        else:
            ty = iy + n["h"] + 13
            parts.append(
                f'    <text x="{n["x"]:.1f}" y="{ty:.1f}" fill="{pal["label_fg"]}" font-size="10.2" '
                f'font-weight="700" text-anchor="middle">{_esc(n["hostname"][:26])}</text>'
            )
            ty += 12.5
            sub_id = n["ip"] or n["mac"]
            if sub_id:
                parts.append(
                    f'    <text x="{n["x"]:.1f}" y="{ty:.1f}" fill="{pal["meta_fg"]}" font-size="9" '
                    f'font-weight="600" text-anchor="middle">{_esc(sub_id[:24])}</text>'
                )
                ty += 11.5
            sub_desc = n["vendor"] or n["model"]
            if sub_desc:
                parts.append(
                    f'    <text x="{n["x"]:.1f}" y="{ty:.1f}" fill="{pal["muted_fg"]}" font-size="8.4" '
                    f'text-anchor="middle">{_esc(sub_desc[:26])}</text>'
                )
        parts.append("  </g>")
    parts.append("</g>")

    # Emit badges layer LAST (always crisp on top of wires, zero overlap!)
    for cx, cy, txt, has_poe in pending_infra_badges:
        _emit_badge(cx, cy, txt, has_poe, max_w=205.0)
    for cx, cy, txt, has_poe in pending_ep_badges:
        _emit_badge(cx, cy, txt, has_poe, max_w=172.0)

    parts.append('<g id="layer-badges">')
    parts.extend(badge_elems)
    parts.append("</g>")

    # Legend bar
    parts.append(
        f'<rect x="32" y="{ly}" width="{canvas_w - 64}" height="60" rx="10" '
        f'fill="{pal["legend_bg"]}" stroke="{pal["legend_border"]}" stroke-width="1.2"/>'
    )
    parts.append(
        f'<text x="52" y="{ly + 22}" fill="{pal["muted_fg"]}" font-size="10" font-weight="700">LEGEND:</text>'
    )
    legend_items = [
        (120, pal["link_wan"], "WAN / ISP Link", True),
        (260, pal["link_core"], "Core Uplink / Trunk", False),
        (430, pal["link_access"], "Switch Interlink", False),
        (580, pal["link_ap"], "Endpoint / AP Link", False),
        (745, pal["link_poe"], "⚡ PoE Powered Port", False),
    ]
    for lx, col, lbl, dashed in legend_items:
        d_attr = ' stroke-dasharray="5,3"' if dashed else ""
        parts.append(
            f'<line x1="{lx}" y1="{ly+18}" x2="{lx+28}" y2="{ly+18}" stroke="{col}" stroke-width="2.6"{d_attr}/>'
        )
        parts.append(
            f'<text x="{lx+35}" y="{ly+22}" fill="{pal["label_fg"]}" font-size="10.2">{lbl}</text>'
        )
    parts.append(
        f'<text x="52" y="{ly + 44}" fill="{pal["muted_fg"]}" font-size="9.6">'
        f'Auto-classified via CDP/LLDP/MNDP + MAC OUI Vendor + PoE telemetry. Click any node in NetOps Studio to inspect live.</text>'
    )
    parts.append(
        f'<text x="{canvas_w - 52}" y="{ly + 44}" fill="{pal["muted_fg"]}" font-size="9.6" text-anchor="end">'
        f'NetOps Studio Topology Engine</text>'
    )
    parts.append("</svg>")
    return "\n".join(parts)


# ---------------------------------------------------------------------------
# High-Resolution SVG Rasterization & Dedicated Topology PDF (Landscape A3)
# ---------------------------------------------------------------------------
def _parse_svg_dims(svg_text: str) -> tuple[float, float]:
    m_vb = re.search(r'viewBox\s*=\s*"([^"]+)"', svg_text or "", re.I)
    if m_vb:
        nums = re.findall(r"[-+]?\d*\.?\d+", m_vb.group(1))
        if len(nums) == 4:
            w, h = float(nums[2]), float(nums[3])
            if w > 0 and h > 0:
                return w, h
    m_w = re.search(r'\bwidth\s*=\s*"([\d.]+)', svg_text or "", re.I)
    m_h = re.search(r'\bheight\s*=\s*"([\d.]+)', svg_text or "", re.I)
    if m_w and m_h:
        w, h = float(m_w.group(1)), float(m_h.group(1))
        if w > 0 and h > 0:
            return w, h
    return 1600.0, 900.0


def svg_to_png_bytes(svg_text: str, target_max_px: int = 3000) -> tuple[bytes, int, int]:
    """Rasterize standalone SVG (including 3D isometric <use> defs) to crisp PNG bytes via resvg-py."""
    import resvg_py
    from PIL import Image

    svg_w, svg_h = _parse_svg_dims(svg_text)
    zoom = min(2.4, max(1.0, float(target_max_px) / max(svg_w, svg_h, 1.0)))
    png_bytes = resvg_py.svg_to_bytes(svg_string=svg_text, zoom=zoom)
    with Image.open(io.BytesIO(png_bytes)) as im:
        img_w, img_h = im.size
    return png_bytes, img_w, img_h


def export_topology_pdf_bytes(
    pages: list[dict[str, Any]],
    organization: str = "Network Operations",
    doc_title: str = "Network Topology Diagram",
) -> bytes:
    """Build a crisp, white-label Landscape A3 PDF containing 1 full uncropped topology per page."""
    from PIL import Image
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A3, landscape
    from reportlab.lib.units import mm
    from reportlab.lib.utils import ImageReader
    from reportlab.pdfgen import canvas as rl_canvas

    if not pages:
        raise ValueError("No topology pages provided for PDF export.")

    page_w, page_h = landscape(A3)
    buf = io.BytesIO()
    c = rl_canvas.Canvas(buf, pagesize=(page_w, page_h))
    c.setTitle(doc_title)
    c.setAuthor(organization)

    navy = colors.HexColor("#002060")
    banner_bg = colors.HexColor("#1E3A8A")
    banner_bd = colors.HexColor("#60A5FA")
    crimson = colors.HexColor("#B91C1C")
    slate_line = colors.HexColor("#94A3B8")
    frame_bd = colors.HexColor("#E2E8F0")
    text_muted = colors.HexColor("#475569")
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M")

    total = len(pages)
    for idx, pg in enumerate(pages, start=1):
        p_title = str(pg.get("title") or doc_title).strip()
        footer_left = str(pg.get("footer_left") or f"{organization}  ·  {doc_title}").strip()

        # White canvas background
        c.setFillColor(colors.white)
        c.rect(0, 0, page_w, page_h, fill=1, stroke=0)

        # Top header strip (zero company logo)
        header_center_y = page_h - 11.5 * mm
        c.setFillColor(navy)
        c.setFont("Helvetica-Bold", 11)
        c.drawString(12 * mm, header_center_y - 3.5, organization[:44])

        # Centered blue title banner matching enterprise topology sheets
        banner_w = min(page_w * 0.56, max(240, len(p_title) * 7.6 + 56))
        banner_h = 11.5 * mm
        bx = (page_w - banner_w) / 2.0
        by = header_center_y - banner_h / 2.0
        c.setFillColor(banner_bg)
        c.setStrokeColor(banner_bd)
        c.setLineWidth(1.1)
        c.roundRect(bx, by, banner_w, banner_h, 4, fill=1, stroke=1)
        c.setFillColor(colors.white)
        c.setFont("Helvetica-Bold", 12)
        c.drawCentredString(page_w / 2.0, header_center_y - 4.0, p_title[:90])

        c.setFillColor(text_muted)
        c.setFont("Helvetica", 8.5)
        c.drawRightString(page_w - 12 * mm, header_center_y - 3.0, now_str)

        # Available full-bleed diagram frame
        fx = 10 * mm
        fy = 14 * mm
        avail_w = page_w - 20 * mm
        avail_h = page_h - 36 * mm
        c.setStrokeColor(frame_bd)
        c.setLineWidth(0.75)
        c.roundRect(fx, fy, avail_w, avail_h, 4, fill=0, stroke=1)

        img_bytes: bytes | None = None
        img_w, img_h = 0, 0
        if pg.get("svg"):
            img_bytes, img_w, img_h = svg_to_png_bytes(str(pg["svg"]), target_max_px=3400)
        elif pg.get("image_bytes"):
            raw = pg["image_bytes"]
            with Image.open(io.BytesIO(raw)) as im:
                if im.mode not in ("RGB", "RGBA"):
                    im = im.convert("RGBA")
                img_w, img_h = im.size
                out_io = io.BytesIO()
                im.save(out_io, format="PNG")
                img_bytes = out_io.getvalue()

        if img_bytes and img_w > 0 and img_h > 0:
            pad = 4 * mm
            box_w = avail_w - 2 * pad
            box_h = avail_h - 2 * pad
            scale = min(box_w / float(img_w), box_h / float(img_h))
            draw_w = img_w * scale
            draw_h = img_h * scale
            draw_x = fx + (avail_w - draw_w) / 2.0
            draw_y = fy + (avail_h - draw_h) / 2.0
            c.drawImage(
                ImageReader(io.BytesIO(img_bytes)),
                draw_x,
                draw_y,
                width=draw_w,
                height=draw_h,
                mask="auto",
            )
        else:
            c.setFillColor(text_muted)
            c.setFont("Helvetica", 11)
            c.drawCentredString(page_w / 2.0, fy + avail_h / 2.0, "No topology image available.")

        # Bottom footer strip + crimson page badge
        c.setStrokeColor(slate_line)
        c.setLineWidth(0.6)
        c.line(12 * mm, 11.5 * mm, page_w - 36 * mm, 11.5 * mm)
        c.setFillColor(text_muted)
        c.setFont("Helvetica", 8)
        c.drawString(12 * mm, 6.8 * mm, footer_left[:140])

        c.setFillColor(crimson)
        c.rect(page_w - 33 * mm, 4.5 * mm, 21 * mm, 8.2 * mm, fill=1, stroke=0)
        c.setFillColor(colors.white)
        c.setFont("Helvetica-Bold", 8)
        c.drawCentredString(page_w - 22.5 * mm, 7.1 * mm, f"{idx} / {total}")

        c.showPage()

    c.save()
    return buf.getvalue()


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
