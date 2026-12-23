# NetOps Studio

A dynamic, offline-first, **read-only** multi-vendor web workbench for network engineers — built with zero web-framework dependencies (Python standard library `ThreadingHTTPServer` + pure HTML/CSS/JS).

Manage multi-site inventories across **30 network vendor drivers**, named SSH credential profiles, batch CSV/XLSX/TXT imports, parallel backups, config diffing, and interactive 3D isometric network topologies — all from a single local browser tab.

## Features

- **Quick Start Dashboard:** Simple 3-step onboarding inside the UI (ID + EN), live workspace stats, export format overview, and vendor wall.
- **Switch & Device Check (Strict Read-Only):** Hardware metadata banner (**Model/Type, OS/Firmware Version, Serial Number, Uptime, PoE Budget**), live interface status, per-port device classification (`AP`, `CCTV`, `PC`, `Phone`, `Printer`, `Server`, `Switch`), PoE wattage badges, CDP/LLDP/MNDP neighbors, MAC table with OUI vendor lookup, and running-config vs startup-config vs baseline unified diffs.
- **Topology Studio (20 Isometric Icons):**
  - Generate standalone 3D isometric SVG network diagrams per **site** or per **single switch** from saved workspace links **or** live CDP/LLDP/MNDP + MAC/OUI + PoE discovery.
  - Automatic endpoint detection & classification: **Access Points, CCTV/IP Cameras, PCs/Workstations, IP Phones, Printers, Servers, and neighbor switches** (using built-in + cached IEEE OUI vendor prefixes).
  - Switch info cards (Model, OS Version, Serial Number, Ports Up/Total, PoE Draw/Budget) and amber PoE wattage badges on powered port links.
  - Built-in 20-icon asset library: `cloud-wan`, `isp-modem`, `router-box`, `sdwan-box`, `firewall-box`, `vpn-gw`, `loadbalancer-box`, `wlc-box`, `sw-core`, `sw-l2`, `sw-instanton`, `sw-cctv`, `server-box`, `aruba-ap`, `aruba-ap-off`, `cctv-cam`, `pc-workstation`, `ip-phone`, `printer-box`, `endpoint-generic`.
  - Scroll-zoom, click-drag pan, Light/Dark themes, click-node-to-inspect jump, SVG download, client-side PNG export, and standalone **Landscape A3 PDF export** (single diagram or multi-page All-Sites Topology Book via `resvg-py` + `reportlab`).
  - Upload and browse existing `.svg`, `.png`, `.jpg`, and `.webp` diagrams.
- **Dynamic Devices, Batch Import & Credentials:**
  - Named SSH credential profiles stored locally in gitignored `data/credentials.json` (never returned in plaintext by the API).
  - Inline credential override for ad-hoc troubleshooting.
  - Batch import from `.csv`, `.xlsx` (flat device list or multi-sheet workbooks with `Device_Inventory`, `VLAN_IP_Subnet`, `Port_Mapping`, `Access_Points`), `.txt`, or bulk text paste.
  - Downloadable sample CSV templates and safe inventory CSV export (zero passwords).
- **Parallel Configuration Backup:** Multi-vendor backup commands (`show running-config`, `/export terse`, `show full-configuration`, `display current-configuration`, `show configuration | display set`, etc.) saved per site + downloadable ZIP archive.
- **Batch Show CLI (Read-Only Guard):** Execute read-only commands (`show`, `display`, `get`, `diagnose sys/hardware/netlink`, MikroTik `print` / `/export terse`) across many devices simultaneously with strict blocking of mutating keywords.
- **White-Label Report Generator (Excel, Full PDF & Topology PDF):** Auto-generate professional as-built documentation per **site**, per **device**, or **All Sites** directly from live SSH polling or saved workspace data — 7-sheet styled `.xlsx` workbook (`Executive_Summary`, `Device_Inventory`, `Switch_CDP_LLDP`, `Port_Mapping`, `VLAN_IP_Subnet`, `Endpoints_and_APs`, `Technical_Findings`), native landscape A4 `.pdf` with high-resolution **3D isometric topology** (identical to Topology Studio, rendered via `resvg-py`), and dedicated **Landscape A3 Topology-Only PDF** (single sheet or multi-page All-Sites book) with zero company logos.

## Supported Vendors & Products (30 Netmiko Drivers)

- **Cisco:** `cisco_ios`, `cisco_nxos`, `cisco_xr`, `cisco_asa`, `cisco_ftd`, `cisco_s300`
- **MikroTik:** `mikrotik_routeros`, `mikrotik_switchos`
- **Aruba / HPE:** `aruba_aoscx`, `aruba_os`, `aruba_osswitch`, `hp_procurve`, `hp_comware`
- **Security / Firewall:** `fortinet`, `paloalto_panos`, `checkpoint_gaia`, `sophos_sfos`
- **Juniper / Huawei / Arista:** `juniper_junos`, `huawei`, `arista_eos`
- **Ubiquiti:** `ubiquiti_edgerouter`, `ubiquiti_edgeswitch`, `ubiquiti_unifiswitch`
- **Other Vendors:** `ruijie_os`, `dell_os10`, `dell_force10`, `extreme_exos`, `f5_tmsh`, `vyos`, `linux`

## Quick Start

### 1. Install Dependencies
```bash
pip install -r requirements.txt
```

### 2. Launch Server
**Windows (PowerShell):** `.\start.ps1` (or double-click `start.bat`)  
Stop: `.\stop.ps1`

**Linux / macOS:**
```bash
chmod +x start.sh && ./start.sh
```

Open `http://127.0.0.1:8899` in your browser and follow the **Quick Start** tab.

## Updating to the Latest Version

Your local `data/` and `logs/` folders (devices, SSH profiles, backups, topologies, reports) are gitignored and **never overwritten** when updating.

- **Windows:** Double-click `update.bat` (or run `.\update.ps1` in PowerShell)
- **Linux / macOS:** Run `./update.sh`
- **Manual (any OS):**
  ```bash
  git pull --ff-only origin main
  pip install -r requirements.txt
  ```

The app also performs a lightweight, offline-safe public check against GitHub on load and shows an **Update Available** badge if a newer commit is published.

## Publish to GitHub Safely

All local data (`data/`, `logs/`, credentials, inventories, backups, topologies) is excluded by `.gitignore`. To push your own fork:

```bash
git init -b main
git add -A
git status   # verify data/ and logs/ are NOT listed
git commit -m "Initial release: NetOps Studio"
git remote add origin https://github.com/<your-username>/<your-repo>.git
git push -u origin main
```

## Optional Environment Variables

| Variable | Purpose |
|---|---|
| `NETOPS_DATA_DIR` | Override default `./data` directory |
| `NETOPS_OUI_DIR` | Override default `./data/oui_cache` directory |
| `NETOPS_EXTRA_BACKUP_DIRS` | Extra baseline directories separated by OS path separator |
| `NETOPS_SSH_USER` / `NETOPS_SSH_PASS` / `NETOPS_SSH_SECRET` | Optional fallback credentials for headless automation |

---

## Panduan Singkat (Bahasa Indonesia)

1. Install dependency: `pip install -r requirements.txt`.
2. Jalankan `start.bat` (atau `.\start.ps1` / `./start.sh`), lalu buka `http://127.0.0.1:8899`.
3. Ikuti 3 langkah di tab **Quick Start** untuk simpan profil SSH, import device secara batch, cek device/port, backup ZIP, dan generate topologi.
4. Semua data lokal otomatis disimpan di folder `data/` yang masuk `.gitignore`, sehingga aman untuk dibagikan di GitHub.
5. **Cara update ke versi terbaru:** double-click `update.bat` (Windows), jalankan `./update.sh` (Linux/macOS), atau manual `git pull --ff-only origin main && pip install -r requirements.txt`. Folder `data/` kamu tetap aman.

## License

MIT
