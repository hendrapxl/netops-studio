"""Zero-dependency HTTP server for NetOps Studio."""

from __future__ import annotations

import argparse
import base64
import io
import json
import mimetypes
import traceback
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlparse

from report_engine import (
    delete_report,
    generate_report,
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
    get_icon_catalog,
    get_topology_file,
    list_topologies,
    upload_topology_asset,
)

STATIC_DIR = APP_DIR / "static"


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
                if not preview and fmt in ("xlsx", "pdf"):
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
                    include_aps=bool(body.get("include_aps", True)),
                    include_endpoints=bool(body.get("include_endpoints", True)),
                    save=bool(body.get("save")),
                    creds=body.get("creds"),
                    profile_id=body.get("profile_id"),
                )
                return self._send_json(res)

            if path == "/api/reports/generate":
                res = generate_report(
                    site_code=body.get("site_code") or "",
                    ips=body.get("ips"),
                    mode=body.get("mode") or "live",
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
