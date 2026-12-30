#!/usr/bin/env python3
"""Live read-only EPC diff watcher for Phase 2 ECO ONE remote-control experiments."""

from __future__ import annotations

import argparse
from datetime import datetime
import os
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from rinai_el import (  # noqa: E402
    ECHONET_PORT,
    EOJ_HYBRID_HEATER,
    EOJ_VENDOR_0F02,
    EOJ_WATER_HEATER,
    EchonetClient,
    decode_property_map,
    format_eoj,
)

TARGETS = (EOJ_HYBRID_HEATER, EOJ_WATER_HEATER, EOJ_VENDOR_0F02)


def main() -> int:
    ap = argparse.ArgumentParser(description="Watch read-only EPC changes across 02A601, 027201, 0F0201")
    ap.add_argument("--target", default=os.environ.get("RINAI_TARGET_IP", "192.0.2.30"))
    ap.add_argument("--bind-ip", default=os.environ.get("RINAI_BIND_IP", "192.0.2.42"))
    ap.add_argument("--port", type=int, default=ECHONET_PORT)
    ap.add_argument("--interval", type=float, default=3.0)
    args = ap.parse_args()

    with EchonetClient(bind_ip=args.bind_ip, local_ip=args.bind_ip, port=args.port) as client:
        get_maps = {}
        for eoj in TARGETS:
            raw_map = client.get_property(args.target, eoj, 0x9F)
            epcs = [e for e in decode_property_map(raw_map or b"") if e not in (0x9D, 0x9E, 0x9F)]
            get_maps[eoj] = epcs
            print(f"Watching {format_eoj(eoj)} ({len(epcs)} EPCs)")

        prev: dict[tuple[str, int], str | None] = {}
        while True:
            ts = datetime.now().strftime("%H:%M:%S")
            for eoj in TARGETS:
                eoj_s = format_eoj(eoj)
                for epc in get_maps[eoj]:
                    val = client.get_property(args.target, eoj, epc, retries=1)
                    hex_v = val.hex().upper() if val is not None else None
                    key = (eoj_s, epc)
                    if key in prev and prev[key] != hex_v:
                        print(f"[{ts}] CHANGE {eoj_s}:0x{epc:02X} {prev[key]} -> {hex_v}")
                    prev[key] = hex_v
            time.sleep(args.interval)


if __name__ == "__main__":
    raise SystemExit(main())
