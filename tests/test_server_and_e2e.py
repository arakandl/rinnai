"""End-to-end tests with a mock UDP ECO ONE server (ephemeral reply port), HTTP API, queue, and CLI."""

from __future__ import annotations

import json
from pathlib import Path
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from rinai_app.config import AppConfig
from rinai_app.controller import RinaiController
from rinai_app.db import RinaiDB
from rinai_app.server import LOOPBACK_ADDRS, RinaiHTTPServer
from rinai_el import (
    EOJ_ELECTRIC_METER,
    EOJ_GAS_METER,
    EOJ_HYBRID_HEATER,
    EOJ_VENDOR_0F02,
    EOJ_WATER_HEATER,
    EOJ_WATER_METER,
    GET,
    GET_RES,
    SETC,
    SETC_SNA,
    SET_RES,
    EchonetClient,
    Frame,
    Property,
    decode_frame,
    encode_frame,
)


def _build_f3(yy: int, mm: int, dd: int, today_val: int) -> bytes:
    vals = [today_val] * 21 + [0xFFFE] * 3 + [1] * 24
    return bytes([yy, mm, dd]) + struct.pack(">48H", *vals)


def _build_f4(yy: int, mm: int, day_val: int) -> bytes:
    vals = [day_val] * 29 + [0xFFFE] * 2 + [2] * 30 + [0xFFFE]
    return bytes([yy, mm]) + struct.pack(">62H", *vals)


def _build_f5(yy: int, mon_val: int) -> bytes:
    vals = [mon_val] * 24
    return bytes([yy]) + struct.pack(">24I", *vals)


class MockEcoOneUDP:
    """Simulates ECO ONE on 127.0.0.2, replying from a different ephemeral port."""

    def __init__(self) -> None:
        self.recv_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.recv_sock.bind(("127.0.0.2", 0))
        self.recv_sock.settimeout(0.2)
        self.port = self.recv_sock.getsockname()[1]

        # Reply from a separate socket (ephemeral source port, just like real ECO ONE!)
        self.reply_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.reply_sock.bind(("127.0.0.2", 0))

        self.stop_event = threading.Event()
        self.thread: threading.Thread | None = None
        self.state: dict[tuple[tuple[int, int, int], int], bytes] = {
            # 02A601
            (EOJ_HYBRID_HEATER, 0x9D): b"\x02\x80\xb0",
            (EOJ_HYBRID_HEATER, 0x9E): b"\x04\xb0\xb6\xb8\xb9",
            (EOJ_HYBRID_HEATER, 0x9F): b"\x0b\x80\x85\x88\xb0\xb2\xb6\xb8\xb9\xc3\xe1\xe2",
            (EOJ_HYBRID_HEATER, 0x80): b"\x30",
            (EOJ_HYBRID_HEATER, 0x85): bytes.fromhex("0022dd8c"),
            (EOJ_HYBRID_HEATER, 0x88): b"\x42",
            (EOJ_HYBRID_HEATER, 0xB0): b"\x41",
            (EOJ_HYBRID_HEATER, 0xB2): b"\x42",
            (EOJ_HYBRID_HEATER, 0xB6): b"\x42",
            (EOJ_HYBRID_HEATER, 0xB8): b"\x41",
            (EOJ_HYBRID_HEATER, 0xB9): bytes([6, 30, 16, 0]),
            (EOJ_HYBRID_HEATER, 0xC3): b"\x42",
            (EOJ_HYBRID_HEATER, 0xE1): struct.pack(">H", 85),
            (EOJ_HYBRID_HEATER, 0xE2): struct.pack(">H", 160),
            # 027201
            (EOJ_WATER_HEATER, 0x9D): b"\x01\x80",
            (EOJ_WATER_HEATER, 0x9E): b"\x05\x80\x90\x91\xe3\xe4",
            (EOJ_WATER_HEATER, 0x9F): b"\x0f\x80\x88\x89\x90\x91\xd0\xd1\xd4\xd5\xe1\xe2\xe3\xe4\xee\xef",
            (EOJ_WATER_HEATER, 0x80): b"\x30",
            (EOJ_WATER_HEATER, 0x88): b"\x42",
            (EOJ_WATER_HEATER, 0x89): b"\x00\x00",
            (EOJ_WATER_HEATER, 0x90): b"\x42",
            (EOJ_WATER_HEATER, 0x91): bytes([20, 30]),
            (EOJ_WATER_HEATER, 0xD0): b"\x42",
            (EOJ_WATER_HEATER, 0xD1): bytes([40]),
            (EOJ_WATER_HEATER, 0xD4): bytes([6]),
            (EOJ_WATER_HEATER, 0xD5): bytes([12]),
            (EOJ_WATER_HEATER, 0xE1): bytes([40]),
            (EOJ_WATER_HEATER, 0xE2): b"\x42",
            (EOJ_WATER_HEATER, 0xE3): b"\x42",
            (EOJ_WATER_HEATER, 0xE4): b"\x42",
            (EOJ_WATER_HEATER, 0xEE): struct.pack(">H", 200),
            (EOJ_WATER_HEATER, 0xEF): b"\x42",
            # Meters
            (EOJ_ELECTRIC_METER, 0x9D): b"\x00",
            (EOJ_ELECTRIC_METER, 0x9E): b"\x00",
            (EOJ_ELECTRIC_METER, 0x9F): b"\x02\xe0\xe2",
            (EOJ_ELECTRIC_METER, 0xE0): struct.pack(">I", 228494),
            (EOJ_ELECTRIC_METER, 0xE2): b"\x02",
            (EOJ_ELECTRIC_METER, 0xF3): _build_f3(26, 12, 29, 10),
            (EOJ_ELECTRIC_METER, 0xF4): _build_f4(26, 12, 300),
            (EOJ_ELECTRIC_METER, 0xF5): _build_f5(26, 5000),
            (EOJ_WATER_METER, 0x9D): b"\x00",
            (EOJ_WATER_METER, 0x9E): b"\x00",
            (EOJ_WATER_METER, 0x9F): b"\x02\xe0\xe1",
            (EOJ_WATER_METER, 0xE0): struct.pack(">I", 440449),
            (EOJ_WATER_METER, 0xE1): b"\x03",
            (EOJ_WATER_METER, 0xF3): _build_f3(26, 12, 29, 15),
            (EOJ_WATER_METER, 0xF4): _build_f4(26, 12, 400),
            (EOJ_WATER_METER, 0xF5): _build_f5(26, 10000),
            (EOJ_GAS_METER, 0x9D): b"\x00",
            (EOJ_GAS_METER, 0x9E): b"\x00",
            (EOJ_GAS_METER, 0x9F): b"\x01\xe0",
            (EOJ_GAS_METER, 0xE0): struct.pack(">I", 271571),
            (EOJ_GAS_METER, 0xF3): _build_f3(26, 12, 29, 8),
            (EOJ_GAS_METER, 0xF4): _build_f4(26, 12, 250),
            (EOJ_GAS_METER, 0xF5): _build_f5(26, 8000),
            (EOJ_GAS_METER, 0xF6): _build_f3(26, 12, 29, 3),
            (EOJ_GAS_METER, 0xF7): _build_f4(26, 12, 70),
            (EOJ_GAS_METER, 0xF8): _build_f5(26, 1500),
            # 0F0201
            (EOJ_VENDOR_0F02, 0x9D): b"\x00",
            (EOJ_VENDOR_0F02, 0x9E): b"\x01\xe1",
            (EOJ_VENDOR_0F02, 0x9F): b"\x02\xd6\xe1",
            (EOJ_VENDOR_0F02, 0xD6): b"\x41",
            (EOJ_VENDOR_0F02, 0xE1): b"\x30",
        }
        self.settable = {
            (EOJ_HYBRID_HEATER, 0xB0),
            (EOJ_HYBRID_HEATER, 0xB6),
            (EOJ_HYBRID_HEATER, 0xB8),
            (EOJ_HYBRID_HEATER, 0xB9),
            (EOJ_WATER_HEATER, 0x80),
            (EOJ_WATER_HEATER, 0x90),
            (EOJ_WATER_HEATER, 0x91),
            (EOJ_WATER_HEATER, 0xE3),
            (EOJ_WATER_HEATER, 0xE4),
            (EOJ_VENDOR_0F02, 0xE1),
        }
        self.delayed_updates: dict[tuple[tuple[int, int, int], int], tuple[int, bytes]] = {}

    def start(self) -> None:
        self.thread = threading.Thread(target=self._loop, daemon=True)
        self.thread.start()

    def stop(self) -> None:
        self.stop_event.set()
        if self.thread:
            self.thread.join(timeout=2.0)
        self.recv_sock.close()
        self.reply_sock.close()

    def _loop(self) -> None:
        while not self.stop_event.is_set():
            try:
                data, addr = self.recv_sock.recvfrom(4096)
            except socket.timeout:
                continue
            except OSError:
                break
            frame = decode_frame(data)
            if frame.esv == GET:
                out_props = []
                for p in frame.properties:
                    key = (frame.deoj, p.epc)
                    if key in self.delayed_updates:
                        rem, new_edt = self.delayed_updates[key]
                        if rem <= 1:
                            self.state[key] = new_edt
                            del self.delayed_updates[key]
                        else:
                            self.delayed_updates[key] = (rem - 1, new_edt)
                    out_props.append(Property(p.epc, self.state.get(key, b"")))
                reply = Frame(frame.tid, frame.deoj, frame.seoj, GET_RES, out_props)
                self.reply_sock.sendto(encode_frame(reply), addr)
            elif frame.esv == SETC:
                p = frame.properties[0]
                key = (frame.deoj, p.epc)
                if key in self.settable:
                    if key not in self.delayed_updates:
                        self.state[key] = p.edt
                    reply = Frame(frame.tid, frame.deoj, frame.seoj, SET_RES, [Property(p.epc, b"")])
                else:
                    reply = Frame(frame.tid, frame.deoj, frame.seoj, SETC_SNA, [Property(p.epc, p.edt)])
                self.reply_sock.sendto(encode_frame(reply), addr)


class TestServerAndE2E(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.mock = MockEcoOneUDP()
        self.mock.start()

        self.config = AppConfig(
            target_ip="127.0.0.2",
            bind_ip="127.0.0.2",
            local_ip="127.0.0.2",
            echonet_port=0,
            target_port=self.mock.port,
            poll_interval_sec=300.0,
            history_sync_interval_sec=300.0,
            queue_tick_sec=60.0,
            db_path=Path(self.tmp.name) / "e2e.db",
            backup_dir=Path(self.tmp.name) / "backups",
            http_host="127.0.0.1",
            http_port=0,
            nichicon_api_url="",
        )
        self.db = RinaiDB(self.config.db_path)
        self.client = EchonetClient(
            bind_ip=self.config.bind_ip,
            local_ip=self.config.local_ip,
            port=0,
            target_port=self.mock.port,
            timeout=1.5,
            min_interval=0.0,
            readback_attempts=4,
            readback_interval=0.0,
        )
        self.controller = RinaiController(self.config, self.db, self.client)
        self.client.open()
        self.controller.poll_once()
        self.controller.sync_meter_history()
        self.controller.capture_diagnostics()

        self.httpd = RinaiHTTPServer(("127.0.0.1", 0), self.controller)
        self.port = self.httpd.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}"
        self.http_thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.http_thread.start()

    def tearDown(self) -> None:
        self.httpd.shutdown()
        self.http_thread.join(timeout=2.0)
        self.httpd.server_close()
        self.client.close()
        self.db.close()
        self.mock.stop()
        self.tmp.cleanup()

    def _req(self, method: str, path: str, body: dict | None = None) -> tuple[int, str]:
        data = json.dumps(body).encode("utf-8") if body is not None else None
        headers = {"Content-Type": "application/json"} if body is not None else {}
        req = Request(self.base_url + path, data=data, headers=headers, method=method)
        try:
            with urlopen(req, timeout=5.0) as resp:
                return resp.status, resp.read().decode("utf-8")
        except HTTPError as exc:
            return exc.code, exc.read().decode("utf-8")

    def test_get_endpoints_and_ui_readonly(self) -> None:
        code, html = self._req("GET", "/")
        self.assertEqual(code, 200)
        self.assertIn("閲覧専用", html)

        for path in (
            "/api/health",
            "/api/status",
            "/api/telemetry",
            "/api/history?granularity=hourly",
            "/api/history?granularity=daily",
            "/api/history?granularity=monthly",
            "/api/events",
            "/api/queue",
            "/api/logs",
            "/api/diagnostics",
            "/api/openapi.json",
            "/api/export/telemetry.csv",
            "/api/export/hourly.csv",
            "/api/export/daily.csv",
            "/api/export/monthly.csv",
        ):
            st, body = self._req("GET", path)
            self.assertEqual(st, 200, f"GET {path} failed: {st}")
            self.assertTrue(body)

        st, diag_raw = self._req("GET", "/api/diagnostics")
        diag = json.loads(diag_raw)
        self.assertEqual(len(diag["objects"]), 6)

    def test_loopback_only_enforcement(self) -> None:
        # Temporarily remove 127.0.0.1 from LOOPBACK_ADDRS to simulate non-loopback client
        orig = set(LOOPBACK_ADDRS)
        try:
            LOOPBACK_ADDRS.discard("127.0.0.1")
            LOOPBACK_ADDRS.discard("::ffff:127.0.0.1")
            st1, _ = self._req("POST", "/api/control/bath-auto", {"enabled": True})
            st2, _ = self._req("DELETE", "/api/queue/1")
            self.assertEqual(st1, 403)
            self.assertEqual(st2, 403)
        finally:
            LOOPBACK_ADDRS.clear()
            LOOPBACK_ADDRS.update(orig)

    def test_all_controls_and_away_keeper(self) -> None:
        self.assertEqual(self._req("POST", "/api/control/bath-auto", {"enabled": True})[0], 200)
        self.assertEqual(self.mock.state[(EOJ_WATER_HEATER, 0xE3)], b"\x41")

        self.assertEqual(self._req("POST", "/api/control/bath-reheat", {"enabled": True})[0], 200)
        self.assertEqual(self.mock.state[(EOJ_WATER_HEATER, 0xE4)], b"\x41")

        self.assertEqual(self._req("POST", "/api/control/bath-timer", {"enabled": True, "time": "21:15"})[0], 200)
        self.assertEqual(self.mock.state[(EOJ_WATER_HEATER, 0x90)], b"\x41")
        self.assertEqual(self.mock.state[(EOJ_WATER_HEATER, 0x91)], bytes([21, 15]))

        self.assertEqual(self._req("POST", "/api/control/boil-mode", {"mode": "manual"})[0], 200)
        self.assertEqual(self.mock.state[(EOJ_HYBRID_HEATER, 0xB0)], b"\x42")

        self.assertEqual(
            self._req("POST", "/api/control/pv-linkage", {"mode": "self_consumption", "start": "09:00", "end": "15:30"})[0],
            200,
        )
        self.assertEqual(self.mock.state[(EOJ_HYBRID_HEATER, 0xB8)], b"\x42")
        self.assertEqual(self.mock.state[(EOJ_HYBRID_HEATER, 0xB9)], bytes([9, 0, 15, 30]))

        self.assertEqual(self._req("POST", "/api/control/aux-heat", {"enabled": True})[0], 200)
        self.assertEqual(self.mock.state[(EOJ_HYBRID_HEATER, 0xB6)], b"\x41")

        # Power OFF requires confirm=true
        self.assertEqual(self._req("POST", "/api/control/heater-power", {"enabled": False})[0], 400)
        self.assertEqual(self._req("POST", "/api/control/heater-power", {"enabled": False, "confirm": True})[0], 200)
        self.assertEqual(self.mock.state[(EOJ_WATER_HEATER, 0x80)], b"\x31")
        self.assertEqual(self._req("POST", "/api/control/heater-power", {"enabled": True})[0], 200)

        # Enable native 01 留守番モード (0F0201:0xE1=0x31) -> simulate revert to 0x30 -> poll restores 0x31
        self.assertEqual(self._req("POST", "/api/control/away-mode", {"enabled": True, "keep_stopped": True})[0], 200)
        self.assertEqual(self.mock.state[(EOJ_VENDOR_0F02, 0xE1)], b"\x31")
        self.mock.state[(EOJ_VENDOR_0F02, 0xE1)] = b"\x30"
        self.controller.poll_once()
        self.assertEqual(self.mock.state[(EOJ_VENDOR_0F02, 0xE1)], b"\x31")

        events = self.db.get_events(limit=20)
        self.assertTrue(any(e["category"] == "away_keeper" for e in events))

    def test_async_readback_retry_succeeds(self) -> None:
        # Simulate ECO ONE returning old value on the first GET after SetC, then new value on the 2nd GET
        self.mock.state[(EOJ_HYBRID_HEATER, 0xB8)] = b"\x41"
        self.mock.delayed_updates[(EOJ_HYBRID_HEATER, 0xB8)] = (2, b"\x42")
        orig_settable = self.mock.settable.copy()
        try:
            # Override behavior cleanly via delayed_updates by temporarily letting GET update after 1 stale read
            res = self.client.set_property(
                "127.0.0.2",
                EOJ_HYBRID_HEATER,
                0xB8,
                b"\x42",
                verify_readback=True,
                readback_attempts=4,
                readback_interval=0.0,
            )
            self.assertTrue(res["ok"])
            self.assertTrue(res["matched"])
            self.assertEqual(res["readback_hex"], "42")
        finally:
            self.mock.settable = orig_settable

    def test_queue_time_condition_cancel_expire(self) -> None:
        # 1. Immediate condition satisfied (remaining_water_l=85 <= 100)
        q1 = self.db.add_queue_item(
            label="残湯少で自動沸き上げ",
            action="boil_mode",
            params={"mode": "manual"},
            conditions={"remaining_hot_water_l_lte": 100},
        )
        # 2. Future time (should stay pending)
        q2 = self.db.add_queue_item(
            label="未来予約",
            action="away_mode",
            params={"enabled": True},
            not_before="2030-03-10T10:05:00+09:00",
        )
        # 3. Expired item
        q3 = self.db.add_queue_item(
            label="期限切れ",
            action="bath_auto",
            params={"enabled": True},
            expires_at="2020-01-01T00:00:00+09:00",
        )
        handled = self.controller.process_queue_once()
        by_id = {h["id"]: h["status"] for h in handled}
        self.assertEqual(by_id[q1["id"]], "executed")
        self.assertEqual(by_id[q3["id"]], "expired")
        self.assertNotIn(q2["id"], by_id)
        self.assertEqual(self.mock.state[(EOJ_HYBRID_HEATER, 0xB0)], b"\x42")

        # Cancel q2 via API
        st, _ = self._req("DELETE", f"/api/queue/{q2['id']}")
        self.assertEqual(st, 200)
        self.assertEqual(self.db.get_queue_item(q2["id"])["status"], "cancelled")

    def test_cli_subprocess(self) -> None:
        cli = str(Path(__file__).resolve().parents[1] / "scripts" / "ecoone_cmd.py")
        base_args = [sys.executable, cli, "--url", self.base_url]

        def run(*args: str) -> str:
            res = subprocess.run([*base_args, *args], capture_output=True, text=True, check=True)
            return res.stdout

        out_status = run("status")
        self.assertIn("85 / 160 L", out_status)
        run("bath", "on")
        self.assertEqual(self.mock.state[(EOJ_WATER_HEATER, 0xE3)], b"\x41")
        run("away", "on", "--reason", "trip")
        self.assertEqual(self.mock.state[(EOJ_VENDOR_0F02, 0xE1)], b"\x31")

        added = json.loads(
            run(
                "queue",
                "add",
                "--label",
                "CLI予約テスト",
                "--action",
                "away_mode",
                "--params",
                '{"enabled":false}',
                "--not-before",
                "2027-03-15T12:00:00+09:00",
            )
        )
        listed = run("queue", "list")
        self.assertIn("CLI予約テスト", listed)
        run("queue", "cancel", str(added["id"]))
        self.assertEqual(self.db.get_queue_item(added["id"])["status"], "cancelled")


if __name__ == "__main__":
    unittest.main()
