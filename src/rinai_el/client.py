"""Thread-safe ECHONET Lite UDP client with strict SET whitelist."""

from __future__ import annotations

import select
import socket
import threading
import time
from typing import Any

from .epc_defs import SAFE_SET_WHITELIST
from .protocol import (
    CONTROLLER_EOJ,
    ECHONET_PORT,
    EOJ,
    GET,
    GET_RES,
    GET_SNA,
    SETC,
    SETC_SNA,
    SET_RES,
    Frame,
    Property,
    decode_frame,
    encode_frame,
    esv_name,
    format_eoj,
)


class EchonetClient:
    """Thread-safe UDP ECHONET Lite client for Rinnai ECO ONE.

    ECO ONE strictly sends replies to destination UDP port 3610 (from an
    ephemeral source port), so reply matching ignores `src_port`.
    Bind to a dedicated secondary IP (e.g. 192.0.2.42) so UDP 3610 never
    conflicts with `nichicon-ess.service` (0.0.0.0:3610 on 192.0.2.41).
    """

    def __init__(
        self,
        bind_ip: str = "0.0.0.0",
        local_ip: str = "",
        port: int = ECHONET_PORT,
        target_port: int = ECHONET_PORT,
        timeout: float = 2.0,
        min_interval: float = 0.06,
        readback_attempts: int = 6,
        readback_interval: float = 0.6,
        seoj: EOJ = CONTROLLER_EOJ,
    ) -> None:
        self.bind_ip = bind_ip or "0.0.0.0"
        self.local_ip = local_ip or self.bind_ip
        self.port = port
        self.target_port = target_port
        self.timeout = timeout
        self.min_interval = min_interval
        self.readback_attempts = max(1, int(readback_attempts))
        self.readback_interval = max(0.0, float(readback_interval))
        self.seoj = seoj
        self._sock: socket.socket | None = None
        self._lock = threading.Lock()
        self._tid = 1
        self._last_tx = 0.0

    def open(self) -> None:
        with self._lock:
            if self._sock is not None:
                return
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            if hasattr(socket, "SO_REUSEPORT"):
                try:
                    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
                except OSError:
                    pass
            sock.bind((self.bind_ip, self.port))
            if self.local_ip and self.local_ip != "0.0.0.0":
                try:
                    sock.setsockopt(
                        socket.IPPROTO_IP,
                        socket.IP_MULTICAST_IF,
                        socket.inet_aton(self.local_ip),
                    )
                except OSError:
                    pass
            sock.setblocking(False)
            self._sock = sock

    def close(self) -> None:
        with self._lock:
            if self._sock is not None:
                self._sock.close()
                self._sock = None

    def __enter__(self) -> EchonetClient:
        self.open()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def _require_sock(self) -> socket.socket:
        if self._sock is None:
            raise RuntimeError("EchonetClient socket is not open")
        return self._sock

    def _next_tid(self) -> int:
        tid = self._tid
        self._tid = (self._tid + 1) & 0xFFFF
        if self._tid == 0:
            self._tid = 1
        return tid

    def _pace(self) -> None:
        if self.min_interval <= 0:
            return
        elapsed = time.monotonic() - self._last_tx
        if elapsed < self.min_interval:
            time.sleep(self.min_interval - elapsed)

    def _drain_pending(self, sock: socket.socket) -> None:
        while True:
            readable, _, _ = select.select([sock], [], [], 0)
            if not readable:
                break
            try:
                sock.recvfrom(4096)
            except BlockingIOError:
                break

    def _get_properties_locked(
        self,
        sock: socket.socket,
        target_ip: str,
        deoj: EOJ,
        epcs: list[int],
        retries: int,
    ) -> dict[int, bytes | None]:
        result: dict[int, bytes | None] = {epc: None for epc in epcs}
        if not epcs:
            return result

        for attempt in range(retries + 1):
            self._drain_pending(sock)
            tid = self._next_tid()
            req = Frame(
                tid=tid,
                seoj=self.seoj,
                deoj=deoj,
                esv=GET,
                properties=[Property(epc=epc, edt=b"") for epc in epcs],
            )
            payload = encode_frame(req)
            self._pace()
            sock.sendto(payload, (target_ip, self.target_port))
            self._last_tx = time.monotonic()

            deadline = time.monotonic() + self.timeout
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                readable, _, _ = select.select([sock], [], [], remaining)
                if not readable:
                    break
                try:
                    data, (src_ip, _src_port) = sock.recvfrom(4096)
                except BlockingIOError:
                    continue
                try:
                    frame = decode_frame(data)
                except ValueError:
                    continue

                if (
                    src_ip == target_ip
                    and frame.tid == tid
                    and frame.seoj == deoj
                    and frame.esv in (GET_RES, GET_SNA)
                ):
                    for prop in frame.properties:
                        if prop.epc in result:
                            result[prop.epc] = prop.edt if prop.pdc > 0 else None
                    return result

            if attempt < retries:
                time.sleep(0.1)

        return result

    def get_properties(
        self,
        target_ip: str,
        deoj: EOJ,
        epcs: list[int],
        retries: int = 2,
    ) -> dict[int, bytes | None]:
        """Send a read-only unicast batch Get (ESV=0x62)."""
        with self._lock:
            sock = self._require_sock()
            return self._get_properties_locked(sock, target_ip, deoj, epcs, retries)

    def get_property(
        self,
        target_ip: str,
        deoj: EOJ,
        epc: int,
        retries: int = 2,
    ) -> bytes | None:
        """Convenience wrapper for single-EPC Get."""
        return self.get_properties(target_ip, deoj, [epc], retries=retries)[epc]

    def set_property(
        self,
        target_ip: str,
        deoj: EOJ,
        epc: int,
        edt: bytes,
        *,
        retries: int = 1,
        verify_readback: bool = True,
        readback_attempts: int | None = None,
        readback_interval: float | None = None,
    ) -> dict[str, Any]:
        """Send a whitelisted SetC (ESV=0x61) with optional read-back verification.

        Raises PermissionError if (deoj, epc) is not in SAFE_SET_WHITELIST.
        """
        allowed_epcs = SAFE_SET_WHITELIST.get(deoj)
        if not allowed_epcs or epc not in allowed_epcs:
            raise PermissionError(
                f"Write blocked by SAFE_SET_WHITELIST: EOJ={format_eoj(deoj)} EPC=0x{epc:02X}"
            )

        sent_hex = edt.hex().upper()
        with self._lock:
            sock = self._require_sock()
            ok = False
            resp_esv: int | None = None

            for attempt in range(retries + 1):
                self._drain_pending(sock)
                tid = self._next_tid()
                req = Frame(
                    tid=tid,
                    seoj=self.seoj,
                    deoj=deoj,
                    esv=SETC,
                    properties=[Property(epc=epc, edt=edt)],
                )
                payload = encode_frame(req)
                self._pace()
                sock.sendto(payload, (target_ip, self.target_port))
                self._last_tx = time.monotonic()

                deadline = time.monotonic() + self.timeout
                got_response = False
                while True:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        break
                    readable, _, _ = select.select([sock], [], [], remaining)
                    if not readable:
                        break
                    try:
                        data, (src_ip, _src_port) = sock.recvfrom(4096)
                    except BlockingIOError:
                        continue
                    try:
                        frame = decode_frame(data)
                    except ValueError:
                        continue

                    if (
                        src_ip == target_ip
                        and frame.tid == tid
                        and frame.seoj == deoj
                        and frame.esv in (SET_RES, SETC_SNA)
                    ):
                        resp_esv = frame.esv
                        ok = frame.esv == SET_RES
                        got_response = True
                        break

                if got_response:
                    break
                if attempt < retries:
                    time.sleep(0.1)

            readback_hex: str | None = None
            matched: bool | None = None
            if ok and verify_readback:
                attempts = max(1, int(readback_attempts if readback_attempts is not None else self.readback_attempts))
                interval = max(0.0, float(readback_interval if readback_interval is not None else self.readback_interval))
                matched = False
                for rb_idx in range(attempts):
                    if interval > 0:
                        time.sleep(interval)
                    rb = self._get_properties_locked(sock, target_ip, deoj, [epc], retries=1).get(epc)
                    if rb is not None:
                        readback_hex = rb.hex().upper()
                        if rb == edt:
                            matched = True
                            break
                    if rb_idx == attempts - 1 and rb is None:
                        matched = False

            return {
                "ok": ok,
                "esv": f"0x{resp_esv:02X}" if resp_esv is not None else None,
                "esv_name": esv_name(resp_esv) if resp_esv is not None else "Timeout",
                "eoj": format_eoj(deoj),
                "epc": f"0x{epc:02X}",
                "sent_hex": sent_hex,
                "readback_hex": readback_hex,
                "matched": matched,
            }
