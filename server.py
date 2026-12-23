"""Zero-dependency HTTP server for NetOps Studio."""

from __future__ import annotations

import argparse
import base64
import io
import json
import mimetypes
import os
import re
import shutil
import subprocess
import sys
import time
import traceback
import urllib.request
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlparse

from report_engine import (
    delete_report,
    generate_report,
    generate_topology_pdf_report,
    get_report_file,
    list_reports,
)
from ssh_ops import (
    backup_switches,
    check_changes,
    discover_topology,
    inspect_port,
    inspect_switch,
    list_backup_batches,
    run_show_batch,
)
from storage import (
    APP_DIR,
    BACKUPS_DIR,
    delete_credential,
    delete_device,
    delete_site,
    delete_vlan,
    ensure_dirs,
    export_devices_csv,
    get_workspace_snapshot,
    import_devices_batch,
    import_vlans_batch,
    list_baselines_for_ip,
    sample_devices_csv,
    sample_vlans_csv,
    upsert_credential,
    upsert_device,
    upsert_site,
    upsert_vlan,
)
from topology_engine import (
    delete_topology,
    export_topology_pdf_bytes,
    get_icon_catalog,
    get_topology_file,
    list_topologies,
    upload_topology_asset,
)

STATIC_DIR = APP_DIR / "static"
VERSION_FILE = APP_DIR / "version.json"
REPO_URL = "https://github.com/hendrapxl/netops-studio"
REPO_API_COMMITS = "https://api.github.com/repos/hendrapxl/netops-studio/commits/main"
REPO_RAW_VERSION = "https://raw.githubusercontent.com/hendrapxl/netops-studio/main/version.json"
_UPDATE_CACHE: dict[str, Any] = {"ts": 0.0, "data": None}


def _find_git_bin() -> str | None:
    git_bin = shutil.which("git")
    if git_bin:
        return git_bin
    local_app = os.environ.get("LOCALAPPDATA", "")
    if local_app:
        cand = os.path.join(local_app, "Programs", "MinGit", "cmd", "git.exe")
        if os.path.isfile(cand):
            return cand
    return None


def _read_local_version() -> dict[str, str]:
    if not VERSION_FILE.is_file():
        return {"version": "0.0.0", "released_at": "", "notes": ""}
    try:
        d = json.loads(VERSION_FILE.read_text(encoding="utf-8"))
        return {
            "version": str(d.get("version") or "0.0.0").strip(),
            "released_at": str(d.get("released_at") or "").strip(),
            "notes": str(d.get("notes") or "").strip(),
        }
    except Exception:
        return {"version": "0.0.0", "released_at": "", "notes": ""}


def _ver_tuple(v: str) -> tuple[int, ...]:
    parts = re.findall(r"\d+", str(v or ""))
    return tuple(int(p) for p in parts[:4]) if parts else (0,)


def _check_github_update(force: bool = False) -> dict[str, Any]:
    now = time.time()
    if not force and _UPDATE_CACHE["data"] is not None and (now - _UPDATE_CACHE["ts"]) < 600:
        return _UPDATE_CACHE["data"]

    local_meta = _read_local_version()
    local_ver = local_meta["version"]
    git_bin = _find_git_bin()
    has_git_repo = bool(git_bin and (APP_DIR / ".git").exists())

    local_sha = ""
    if has_git_repo and git_bin:
        try:
            local_sha = subprocess.check_output(
                [git_bin, "-C", str(APP_DIR), "rev-parse", "HEAD"],
                text=True,
                timeout=3,
                stderr=subprocess.DEVNULL,
            ).strip()
        except Exception:
            local_sha = ""

    remote_ver = ""
    remote_notes = ""
    remote_date = ""
    remote_sha = ""
    remote_msg = ""
    checked_any = False

    # 1. Check public version.json (works for BOTH git clone AND ZIP downloaders)
    try:
        req_v = urllib.request.Request(
            f"{REPO_RAW_VERSION}?t={int(now)}",
            headers={"User-Agent": "NetOps-Studio", "Cache-Control": "no-cache"},
        )
        with urllib.request.urlopen(req_v, timeout=3.5) as resp:
            vj = json.loads(resp.read().decode("utf-8"))
        remote_ver = str(vj.get("version") or "").strip()
        remote_notes = str(vj.get("notes") or "").strip()
        remote_date = str(vj.get("released_at") or "").strip()
        checked_any = True
    except Exception:
        pass

    # 2. Check latest commit SHA (when local .git is present)
    if local_sha:
        try:
            req_c = urllib.request.Request(
                REPO_API_COMMITS,
                headers={"User-Agent": "NetOps-Studio", "Accept": "application/vnd.github+json"},
            )
            with urllib.request.urlopen(req_c, timeout=3.5) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
            remote_sha = str(payload.get("sha") or "").strip()
            commit_info = payload.get("commit") or {}
            remote_msg = str(commit_info.get("message") or "").splitlines()[0].strip()[:140]
            if not remote_date:
                remote_date = str((commit_info.get("committer") or {}).get("date") or "")[:10]
            checked_any = True
        except Exception:
            pass

    ver_newer = bool(remote_ver and _ver_tuple(remote_ver) > _ver_tuple(local_ver))
    sha_diff = bool(remote_sha and local_sha and remote_sha != local_sha)
    update_available = ver_newer or sha_diff

    res = {
        "checked": checked_any,
        "offline": not checked_any,
        "update_available": update_available,
        "can_self_update": has_git_repo,
        "local_version": local_ver,
        "remote_version": remote_ver or local_ver,
        "local_sha": local_sha[:7],
        "remote_sha": remote_sha[:7],
        "remote_message": remote_notes if ver_newer and remote_notes else (remote_msg or remote_notes),
        "remote_date": remote_date,
        "repo_url": REPO_URL,
    }
    _UPDATE_CACHE.update({"ts": now, "data": res})
    return res


def _apply_github_update() -> dict[str, Any]:
    git_bin = _find_git_bin()
    if not git_bin or not (APP_DIR / ".git").exists():
        return {
            "ok": False,
            "updated": False,
            "message": "Folder ini bukan hasil git clone. Silakan download ZIP terbaru dari GitHub lalu timpa file kode (jangan hapus folder data/).",
            "repo_url": REPO_URL,
        }
    try:
        git_out = subprocess.check_output(
            [git_bin, "-C", str(APP_DIR), "pull", "--ff-only", "origin", "main"],
            text=True,
            timeout=45,
            stderr=subprocess.STDOUT,
        ).strip()
    except subprocess.CalledProcessError as e:
        return {
            "ok": False,
            "updated": False,
            "git_output": (e.output or str(e)).strip(),
            "message": "git pull gagal. Pastikan ada koneksi internet dan tidak ada konflik edit lokal.",
            "repo_url": REPO_URL,
        }
    except Exception as e:
        return {"ok": False, "updated": False, "message": str(e), "repo_url": REPO_URL}

    pip_out = ""
    try:
        req_file = str(APP_DIR / "requirements.txt")
        pip_out = subprocess.check_output(
            [sys.executable, "-m", "pip", "install", "-r", req_file],
            text=True,
            timeout=120,
            stderr=subprocess.STDOUT,
        ).strip()
    except Exception as e:
        pip_out = f"Warning pip install: {e}"

    _UPDATE_CACHE.update({"ts": 0.0, "data": None})
    return {
        "ok": True,
        "updated": "already up to date" not in git_out.lower(),
        "git_output": git_out[-1200:],
        "pip_output": pip_out[-800:],
        "message": "Update selesai! Folder data/ tetap aman. Restart aplikasi (stop.ps1 lalu start.bat / ./start.sh) untuk memuat versi terbaru.",
    }


class NetOpsHandler(BaseHTTPRequestHandler):
    server_version = "NetOpsStudio/2.1"

    def log_message(self, format: str, *args: Any) -> None:
        print(f"[{self.log_date_time_string()}] {self.address_string()} {format % args}")

    def _send_bytes(
        self,
        body: bytes,
        status: int = 200,
        content_type: str = "application/octet-stream",
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _send_json(self, payload: Any, status: int = 200) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send_bytes(raw, status=status, content_type="application/json; charset=utf-8")

    def _read_json(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length") or "0")
        if length <= 0:
            return {}
        if length > 60 * 1024 * 1024:
            raise ValueError("Request payload exceeds 60MB limit.")
        raw = self.rfile.read(length)
        return json.loads(raw.decode("utf-8"))

    def _serve_static(self, rel_path: str) -> None:
        target = (STATIC_DIR / rel_path).resolve()
        if not str(target).startswith(str(STATIC_DIR.resolve())) or not target.is_file():
            self._send_json({"error": "Not found"}, status=404)
            return
        mime, _ = mimetypes.guess_type(str(target))
        ctype = mime or "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/javascript", "application/json"):
            ctype += "; charset=utf-8"
        self._send_bytes(target.read_bytes(), status=200, content_type=ctype)

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query)

        try:
            if path in ("/", "/index.html"):
                return self._serve_static("index.html")
            if path.startswith("/static/"):
                return self._serve_static(path[len("/static/"):])
            if path == "/api/health":
                return self._send_json({"status": "ok", "app": "NetOps Studio", "version": "2.1"})
            if path == "/api/update-check":
                force = qs.get("force", ["0"])[0] == "1"
                return self._send_json(_check_github_update(force=force))
            if path in ("/api/workspace", "/api/inventory"):
                return self._send_json(get_workspace_snapshot())
            if path == "/api/devices/export":
                csv_txt = export_devices_csv()
                return self._send_bytes(
                    csv_txt.encode("utf-8"),
                    status=200,
                    content_type="text/csv; charset=utf-8",
                    extra_headers={"Content-Disposition": 'attachment; filename="netops_devices_export.csv"'},
                )
            if path == "/api/templates/devices.csv":
                return self._send_bytes(
                    sample_devices_csv().encode("utf-8"),
                    status=200,
                    content_type="text/csv; charset=utf-8",
                    extra_headers={"Content-Disposition": 'attachment; filename="sample_devices.csv"'},
                )
            if path == "/api/templates/vlans.csv":
                return self._send_bytes(
                    sample_vlans_csv().encode("utf-8"),
                    status=200,
                    content_type="text/csv; charset=utf-8",
                    extra_headers={"Content-Disposition": 'attachment; filename="sample_vlans.csv"'},
                )
            if path == "/api/baselines":
                ip = (qs.get("ip", [""])[0]).strip()
                if not ip:
                    return self._send_json({"error": "Parameter 'ip' is required."}, status=400)
                return self._send_json({"ip": ip, "baselines": list_baselines_for_ip(ip)})
            if path == "/api/backups":
                return self._send_json({"batches": list_backup_batches()})
            if path == "/api/backups/file":
                rel = (qs.get("path", [""])[0]).strip()
                download = qs.get("download", ["0"])[0] == "1"
                if not rel:
                    return self._send_json({"error": "Parameter 'path' is required."}, status=400)
                target = (BACKUPS_DIR / rel).resolve()
                if not str(target).startswith(str(BACKUPS_DIR.resolve())) or not target.is_file():
                    return self._send_json({"error": "Backup file not found"}, status=404)
                headers = {}
                if download:
                    headers["Content-Disposition"] = f'attachment; filename="{target.name}"'
                return self._send_bytes(
                    target.read_bytes(),
                    status=200,
                    content_type="text/plain; charset=utf-8",
                    extra_headers=headers,
                )
            if path == "/api/backups/zip":
                batch = (qs.get("batch", [""])[0]).strip()
                if not batch:
                    return self._send_json({"error": "Parameter 'batch' is required."}, status=400)
                bdir = (BACKUPS_DIR / batch).resolve()
                if not str(bdir).startswith(str(BACKUPS_DIR.resolve())) or not bdir.is_dir():
                    return self._send_json({"error": "Batch not found"}, status=404)
                zpath = bdir / f"backup_{batch}.zip"
                if zpath.is_file():
                    zbytes = zpath.read_bytes()
                else:
                    buf = io.BytesIO()
                    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
                        for f in sorted(bdir.rglob("*.txt")):
                            zf.write(f, arcname=str(f.relative_to(bdir)).replace("\\", "/"))
                    zbytes = buf.getvalue()
                return self._send_bytes(
                    zbytes,
                    status=200,
                    content_type="application/zip",
                    extra_headers={"Content-Disposition": f'attachment; filename="backup_{batch}.zip"'},
                )
            if path == "/api/topologies":
                return self._send_json({"topologies": list_topologies()})
            if path == "/api/topologies/icons":
                return self._send_json(get_icon_catalog())
            if path == "/api/topologies/file":
                tid = (qs.get("id", [""])[0]).strip()
                download = qs.get("download", ["0"])[0] == "1"
                fpath, ctype, fname = get_topology_file(tid)
                headers = {}
                if download:
                    headers["Content-Disposition"] = f'attachment; filename="{fname}"'
                return self._send_bytes(fpath.read_bytes(), status=200, content_type=ctype, extra_headers=headers)
            if path == "/api/reports":
                return self._send_json({"reports": list_reports()})
            if path == "/api/reports/download":
                rid = (qs.get("id", [""])[0]).strip()
                fmt = (qs.get("fmt", ["xlsx"])[0]).strip().lower()
                preview = qs.get("preview", ["0"])[0] == "1"
                fpath, ctype, fname = get_report_file(rid, fmt)
                headers = {}
                if not preview and fmt in ("xlsx", "pdf", "topo_pdf"):
                    headers["Content-Disposition"] = f'attachment; filename="{fname}"'
                return self._send_bytes(fpath.read_bytes(), status=200, content_type=ctype, extra_headers=headers)

            return self._send_json({"error": "Endpoint not found"}, status=404)
        except FileNotFoundError as e:
            return self._send_json({"error": str(e)}, status=404)
        except ValueError as e:
            return self._send_json({"error": str(e)}, status=400)
        except Exception as e:
            traceback.print_exc()
            return self._send_json({"error": str(e)}, status=500)

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path

        try:
            body = self._read_json()

            if path == "/api/update-apply":
                return self._send_json(_apply_github_update())

            if path == "/api/sites":
                return self._send_json(upsert_site(body))
            if path == "/api/devices":
                return self._send_json(upsert_device(body))
            if path == "/api/devices/import":
                content_b64 = body.get("content_b64") or ""
                content_bytes = base64.b64decode(content_b64) if content_b64 else None
                res = import_devices_batch(
                    content_bytes=content_bytes,
                    filename=body.get("filename") or "",
                    text_content=body.get("text") or "",
                    default_site=body.get("default_site") or "DEFAULT",
                    default_cred_id=body.get("default_cred_id") or "",
                    default_device_type=body.get("default_device_type") or "cisco_ios",
                    mode=body.get("mode") or "merge",
                )
                return self._send_json(res)
            if path == "/api/vlans":
                return self._send_json(upsert_vlan(body))
            if path == "/api/vlans/import":
                content_b64 = body.get("content_b64") or ""
                content_bytes = base64.b64decode(content_b64) if content_b64 else None
                res = import_vlans_batch(
                    content_bytes=content_bytes,
                    filename=body.get("filename") or "",
                    text_content=body.get("text") or "",
                    default_site=body.get("default_site") or "DEFAULT",
                )
                return self._send_json(res)
            if path == "/api/credentials":
                return self._send_json({"credentials": upsert_credential(body), "workspace": get_workspace_snapshot()})

            if path == "/api/topologies/upload":
                rec = upload_topology_asset(
                    filename=body.get("filename") or "",
                    content_b64=body.get("content_b64") or "",
                    title=body.get("title") or "",
                    site_code=body.get("site_code") or "",
                )
                return self._send_json({"ok": True, "topology": rec, "topologies": list_topologies()})
            if path == "/api/topologies/generate":
                res = discover_topology(
                    ips=body.get("ips"),
                    site_code=body.get("site_code") or "",
                    title=body.get("title") or "",
                    theme=body.get("theme") or "light",
                    mode=body.get("mode") or "saved",
                    layout=body.get("layout") or "blueprint",
                    include_aps=bool(body.get("include_aps", True)),
                    include_endpoints=bool(body.get("include_endpoints", True)),
                    save=bool(body.get("save")),
                    creds=body.get("creds"),
                    profile_id=body.get("profile_id"),
                )
                return self._send_json(res)

            if path == "/api/topologies/export-pdf":
                org = (body.get("organization") or "Network Operations").strip()
                title = (body.get("title") or "Network Topology Diagram").strip()
                if body.get("all_sites"):
                    ws = get_workspace_snapshot()
                    mode = body.get("mode") or "saved"
                    theme = body.get("theme") or "light"
                    layout = body.get("layout") or "blueprint"
                    include_aps = bool(body.get("include_aps", True))
                    include_endpoints = bool(body.get("include_endpoints", True))
                    creds = body.get("creds")
                    profile_id = body.get("profile_id")
                    pages = []
                    sites_with_devs = [
                        s
                        for s in ws.get("sites", [])
                        if any(d.get("site_code", "").upper() == s.get("code", "").upper() for d in ws.get("devices", []))
                    ]
                    if sites_with_devs:
                        for s in sites_with_devs:
                            sc_i = s["code"]
                            sn_i = s.get("name") or sc_i
                            res = discover_topology(
                                site_code=sc_i,
                                title=f"{sn_i} ({sc_i})",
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
                                    "title": f"{sn_i} ({sc_i})",
                                    "svg": res["svg"],
                                    "footer_left": f"{org}  ·  {sc_i} ({sn_i})  ·  {res['node_count']} nodes, {res['link_count']} links",
                                }
                            )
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
                    pdf_bytes = export_topology_pdf_bytes(pages, organization=org, doc_title="Network Topology — All Sites")
                    return self._send_bytes(
                        pdf_bytes,
                        status=200,
                        content_type="application/pdf",
                        extra_headers={"Content-Disposition": 'attachment; filename="Network_Topology_All_Sites.pdf"'},
                    )

                svg_text = body.get("svg") or ""
                tid = (body.get("id") or "").strip()
                pg: dict[str, Any] = {"title": title, "footer_left": f"{org}  ·  {title}"}
                if svg_text:
                    pg["svg"] = svg_text
                elif tid:
                    fpath, ctype, _fname = get_topology_file(tid)
                    if "svg" in ctype or fpath.suffix.lower() == ".svg":
                        pg["svg"] = fpath.read_text(encoding="utf-8", errors="replace")
                    else:
                        pg["image_bytes"] = fpath.read_bytes()
                else:
                    return self._send_json({"error": "Provide 'svg', 'id', or 'all_sites': true."}, status=400)
                pdf_bytes = export_topology_pdf_bytes([pg], organization=org, doc_title=title)
                slug = re.sub(r"[^A-Za-z0-9_-]+", "_", title).strip("_")[:56] or "topology"
                return self._send_bytes(
                    pdf_bytes,
                    status=200,
                    content_type="application/pdf",
                    extra_headers={"Content-Disposition": f'attachment; filename="{slug}.pdf"'},
                )

            if path == "/api/reports/generate":
                res = generate_report(
                    site_code=body.get("site_code") or "",
                    ips=body.get("ips"),
                    mode=body.get("mode") or "live",
                    layout=body.get("layout") or "blueprint",
                    organization=body.get("organization") or "",
                    project_title=body.get("project_title") or "",
                    author=body.get("author") or "",
                    doc_version=body.get("doc_version") or "1.0",
                    include_aps=bool(body.get("include_aps", True)),
                    include_endpoints=bool(body.get("include_endpoints", True)),
                    creds=body.get("creds"),
                    profile_id=body.get("profile_id"),
                )
                return self._send_json(res)

            if path == "/api/reports/topology-pdf":
                res = generate_topology_pdf_report(
                    site_code=body.get("site_code") or "",
                    ips=body.get("ips"),
                    mode=body.get("mode") or "live",
                    layout=body.get("layout") or "blueprint",
                    organization=body.get("organization") or "",
                    project_title=body.get("project_title") or "",
                    author=body.get("author") or "",
                    doc_version=body.get("doc_version") or "1.0",
                    include_aps=bool(body.get("include_aps", True)),
                    include_endpoints=bool(body.get("include_endpoints", True)),
                    theme=body.get("theme") or "light",
                    creds=body.get("creds"),
                    profile_id=body.get("profile_id"),
                )
                return self._send_json(res)

            if path == "/api/inspect/switch":
                ip = (body.get("ip") or "").strip()
                if not ip:
                    return self._send_json({"error": "Device IP is required."}, status=400)
                return self._send_json(inspect_switch(ip, body.get("creds"), body.get("profile_id")))

            if path == "/api/inspect/port":
                ip = (body.get("ip") or "").strip()
                port = (body.get("port") or "").strip()
                if not ip or not port:
                    return self._send_json({"error": "IP and port are required."}, status=400)
                return self._send_json(inspect_port(ip, port, body.get("creds"), body.get("profile_id")))

            if path == "/api/check-changes":
                ip = (body.get("ip") or "").strip()
                if not ip:
                    return self._send_json({"error": "Device IP is required."}, status=400)
                return self._send_json(
                    check_changes(ip, body.get("baseline_id"), body.get("creds"), body.get("profile_id"))
                )

            if path == "/api/backup":
                return self._send_json(
                    backup_switches(
                        body.get("ips") or [],
                        bool(body.get("include_audit")),
                        body.get("creds"),
                        body.get("profile_id"),
                    )
                )

            if path == "/api/cli":
                return self._send_json(
                    run_show_batch(
                        body.get("ips") or [],
                        body.get("command") or "",
                        body.get("creds"),
                        body.get("profile_id"),
                    )
                )

            return self._send_json({"error": "Endpoint not found"}, status=404)
        except ValueError as e:
            return self._send_json({"error": str(e)}, status=400)
        except Exception as e:
            traceback.print_exc()
            return self._send_json({"error": str(e)}, status=500)

    def do_DELETE(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query)
        try:
            if path == "/api/sites":
                code = (qs.get("code", [""])[0]).strip()
                return self._send_json(delete_site(code))
            if path == "/api/devices":
                key = (qs.get("ip", [""])[0] or qs.get("id", [""])[0]).strip()
                return self._send_json(delete_device(key))
            if path == "/api/vlans":
                sc = (qs.get("site_code", [""])[0]).strip()
                vid = int(qs.get("vlan_id", ["0"])[0])
                return self._send_json(delete_vlan(sc, vid))
            if path == "/api/credentials":
                cid = (qs.get("id", [""])[0]).strip()
                return self._send_json({"credentials": delete_credential(cid), "workspace": get_workspace_snapshot()})
            if path == "/api/topologies":
                tid = (qs.get("id", [""])[0]).strip()
                return self._send_json({"topologies": delete_topology(tid)})
            if path == "/api/reports":
                rid = (qs.get("id", [""])[0]).strip()
                return self._send_json({"reports": delete_report(rid)})
            return self._send_json({"error": "Endpoint not found"}, status=404)
        except ValueError as e:
            return self._send_json({"error": str(e)}, status=400)
        except Exception as e:
            traceback.print_exc()
            return self._send_json({"error": str(e)}, status=500)


def main() -> None:
    parser = argparse.ArgumentParser(description="NetOps Studio — Dynamic Network Operations Web App")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8899)
    args = parser.parse_args()

    ensure_dirs()
    snap = get_workspace_snapshot()
    server = ThreadingHTTPServer((args.host, args.port), NetOpsHandler)
    print(
        f"NetOps Studio v2.0 listening on http://{args.host}:{args.port} "
        f"(sites={snap['stats']['site_count']}, devices={snap['stats']['device_count']}, "
        f"creds={snap['stats']['credential_count']})"
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down...")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
