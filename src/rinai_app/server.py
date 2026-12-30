"""HTTP server serving the read-only Web UI and loopback-only Agent Control API."""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from .controller import RinaiController

STATIC_DIR = Path(__file__).resolve().parent / "static"
LOOPBACK_ADDRS = {"127.0.0.1", "::1", "::ffff:127.0.0.1"}

OPENAPI_SPEC: dict[str, Any] = {
    "openapi": "3.0.3",
    "info": {
        "title": "Rinnai ECO ONE Local API",
        "version": "1.0.0",
        "description": (
            "Read-only monitoring endpoints and loopback-only control/queue endpoints "
            "for Rinnai ECO ONE via ECHONET Lite."
        ),
    },
    "paths": {
        "/api/health": {"get": {"summary": "Health check"}},
        "/api/status": {"get": {"summary": "Current status, telemetry, away mode, queue, today summary"}},
        "/api/telemetry": {"get": {"summary": "Telemetry time series (?hours=24&limit=2000)"}},
        "/api/history": {"get": {"summary": "Meter history (?granularity=hourly|daily|monthly&limit=N)"}},
        "/api/events": {"get": {"summary": "State transition events (?limit=50)"}},
        "/api/queue": {
            "get": {"summary": "List queued commands (?status=&limit=50)"},
            "post": {"summary": "Enqueue command (loopback only)"},
        },
        "/api/queue/{id}": {"delete": {"summary": "Cancel pending queued command (loopback only)"}},
        "/api/logs": {"get": {"summary": "Control operation logs (?limit=50)"}},
        "/api/diagnostics": {"get": {"summary": "Latest raw EPC diagnostics snapshot for all 6 EOJs"}},
        "/api/control/bath-auto": {"post": {"summary": "Set bath auto ON/OFF (027201:0xE3, loopback only)"}},
        "/api/control/bath-reheat": {"post": {"summary": "Set bath reheat ON/OFF (027201:0xE4, loopback only)"}},
        "/api/control/bath-timer": {"post": {"summary": "Set bath ON timer & time (027201:0x90/0x91, loopback only)"}},
        "/api/control/boil-mode": {"post": {"summary": "Set boil mode auto|manual|stop (02A601:0xB0, loopback only)"}},
        "/api/control/pv-linkage": {"post": {"summary": "Set PV linkage mode & window (02A601:0xB8/0xB9, loopback only)"}},
        "/api/control/aux-heat": {"post": {"summary": "Set auxiliary heat mode ON/OFF (02A601:0xB6, loopback only)"}},
        "/api/control/away-mode": {"post": {"summary": "Enable/disable away mode with keeper (02A601:0xB0, loopback only)"}},
        "/api/control/heater-power": {"post": {"summary": "Set heater power ON/OFF; OFF requires confirm=true (027201:0x80, loopback only)"}},
        "/api/control/sync-history": {"post": {"summary": "Trigger meter history sync (loopback only)"}},
        "/api/control/refresh-diagnostics": {"post": {"summary": "Capture fresh read-only raw EPC snapshot for all 6 EOJs (loopback only)"}},
    },
}


class RinaiHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, server_address: tuple[str, int], controller: RinaiController) -> None:
        self.controller = controller
        super().__init__(server_address, RinaiRequestHandler)


class RinaiRequestHandler(BaseHTTPRequestHandler):
    server: RinaiHTTPServer

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return

    def _is_loopback(self) -> bool:
        addr = self.client_address[0] if self.client_address else ""
        return addr in LOOPBACK_ADDRS

    def _require_loopback(self) -> bool:
        if not self._is_loopback():
            self._send_json(403, {"error": "Forbidden: mutating API endpoints are loopback-only"})
            return False
        return True

    def _send_json(self, status: int, data: Any) -> None:
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_text(self, status: int, content_type: str, text: str, filename: str | None = None) -> None:
        body = text.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if filename:
            self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
        self.end_headers()
        self.wfile.write(body)

    def _read_json_body(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length") or "0")
        if length <= 0:
            return {}
        if length > 1_048_576:
            raise ValueError("Request body too large")
        raw = self.rfile.read(length).decode("utf-8")
        if not raw.strip():
            return {}
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise ValueError("JSON body must be an object")
        return data

    def _qs_int(self, qs: dict[str, list[str]], key: str, default: int) -> int:
        vals = qs.get(key)
        if not vals or not vals[0].strip():
            return default
        return int(vals[0].strip())

    def _qs_float(self, qs: dict[str, list[str]], key: str, default: float) -> float:
        vals = qs.get(key)
        if not vals or not vals[0].strip():
            return default
        return float(vals[0].strip())

    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query)
        ctrl = self.server.controller

        try:
            if path in ("/", "/index.html"):
                html_path = STATIC_DIR / "index.html"
                self._send_text(
                    200,
                    "text/html; charset=utf-8",
                    html_path.read_text(encoding="utf-8"),
                )
                return

            if path == "/api/health":
                st = ctrl.get_status()
                self._send_json(
                    200,
                    {
                        "status": "ok",
                        "online": st["online"],
                        "last_poll_at": st["last_poll_at"],
                        "target_ip": st["target_ip"],
                    },
                )
                return

            if path == "/api/status":
                self._send_json(200, ctrl.get_status())
                return

            if path == "/api/telemetry":
                hours = self._qs_float(qs, "hours", 24.0)
                limit = self._qs_int(qs, "limit", 2000)
                rows = ctrl.db.get_telemetry_series(hours=hours, limit=limit)
                self._send_json(200, {"hours": hours, "count": len(rows), "items": rows})
                return

            if path == "/api/history":
                gran = (qs.get("granularity") or ["hourly"])[0]
                lim_raw = (qs.get("limit") or [""])[0].strip()
                limit = int(lim_raw) if lim_raw else None
                rows = ctrl.db.get_meter_history(granularity=gran, limit=limit)
                self._send_json(200, {"granularity": gran, "count": len(rows), "items": rows})
                return

            if path == "/api/events":
                limit = self._qs_int(qs, "limit", 50)
                rows = ctrl.db.get_events(limit=limit)
                self._send_json(200, {"count": len(rows), "items": rows})
                return

            if path == "/api/queue":
                status = (qs.get("status") or [""])[0].strip() or None
                limit = self._qs_int(qs, "limit", 50)
                rows = ctrl.db.list_queue_items(status=status, limit=limit)
                self._send_json(200, {"count": len(rows), "items": rows})
                return

            if path == "/api/logs":
                limit = self._qs_int(qs, "limit", 50)
                rows = ctrl.db.get_control_logs(limit=limit)
                self._send_json(200, {"count": len(rows), "items": rows})
                return

            if path == "/api/diagnostics":
                snap = ctrl.db.get_app_state("diagnostics_snapshot")
                if snap is None:
                    snap = {"captured_at": None, "target_ip": ctrl.config.target_ip, "objects": {}}
                self._send_json(200, snap)
                return

            if path == "/api/openapi.json":
                self._send_json(200, OPENAPI_SPEC)
                return

            if path in (
                "/api/export/telemetry.csv",
                "/api/export/hourly.csv",
                "/api/export/daily.csv",
                "/api/export/monthly.csv",
            ):
                table = path.rsplit("/", 1)[1].removesuffix(".csv")
                days_raw = (qs.get("days") or [""])[0].strip()
                days = int(days_raw) if days_raw else None
                csv_text = ctrl.db.export_csv(table, days=days)
                self._send_text(
                    200,
                    "text/csv; charset=utf-8",
                    csv_text,
                    filename=f"rinai-{table}.csv",
                )
                return

            self._send_json(404, {"error": f"Not found: {path}"})
        except ValueError as exc:
            self._send_json(400, {"error": str(exc)})
        except Exception as exc:
            self._send_json(500, {"error": str(exc)})

    def do_POST(self) -> None:  # noqa: N802
        if not self._require_loopback():
            return

        parsed = urlparse(self.path)
        path = parsed.path
        ctrl = self.server.controller

        try:
            body = self._read_json_body()
        except (ValueError, json.JSONDecodeError) as exc:
            self._send_json(400, {"error": f"Invalid JSON body: {exc}"})
            return

        action_map = {
            "/api/control/bath-auto": "bath_auto",
            "/api/control/bath-reheat": "bath_reheat",
            "/api/control/bath-timer": "bath_timer",
            "/api/control/boil-mode": "boil_mode",
            "/api/control/pv-linkage": "pv_linkage",
            "/api/control/aux-heat": "aux_heat_mode",
            "/api/control/away-mode": "away_mode",
            "/api/control/heater-power": "heater_power",
        }

        try:
            if path in action_map:
                res = ctrl.execute_action(action_map[path], body, source="api")
                ok = True
                if "ok" in res:
                    ok = bool(res["ok"])
                elif "result" in res and isinstance(res["result"], dict):
                    ok = bool(res["result"].get("ok", False))
                self._send_json(200 if ok else 502, res)
                return

            if path == "/api/control/sync-history":
                res = ctrl.sync_meter_history()
                self._send_json(200, res)
                return

            if path == "/api/control/refresh-diagnostics":
                res = ctrl.capture_diagnostics()
                self._send_json(200, res)
                return

            if path == "/api/queue":
                item = ctrl.db.add_queue_item(
                    label=str(body.get("label") or body.get("action") or ""),
                    action=str(body.get("action") or ""),
                    params=body.get("params") if isinstance(body.get("params"), dict) else {},
                    not_before=body.get("not_before"),
                    expires_at=body.get("expires_at"),
                    conditions=body.get("conditions") if isinstance(body.get("conditions"), dict) else {},
                )
                self._send_json(201, item)
                return

            self._send_json(404, {"error": f"Not found: {path}"})
        except PermissionError as exc:
            self._send_json(403, {"error": str(exc)})
        except ValueError as exc:
            self._send_json(400, {"error": str(exc)})
        except Exception as exc:
            self._send_json(500, {"error": str(exc)})

    def do_DELETE(self) -> None:  # noqa: N802
        if not self._require_loopback():
            return

        parsed = urlparse(self.path)
        path = parsed.path
        ctrl = self.server.controller

        if path.startswith("/api/queue/"):
            raw_id = path.removeprefix("/api/queue/").strip()
            try:
                item_id = int(raw_id)
            except ValueError:
                self._send_json(400, {"error": f"Invalid queue id: {raw_id!r}"})
                return
            item = ctrl.db.cancel_queue_item(item_id)
            if item is None:
                self._send_json(404, {"error": f"Queue item {item_id} not found"})
                return
            self._send_json(200, item)
            return

        self._send_json(404, {"error": f"Not found: {path}"})
