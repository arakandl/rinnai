#!/usr/bin/env python3
"""Strictly read-only ECHONET Lite discovery & property map dump for Rinnai ECO ONE."""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from rinai_el import (  # noqa: E402
    ECHONET_PORT,
    NODE_PROFILE_EOJ,
    EchonetClient,
    decode_property_map,
    format_eoj,
)


def main() -> int:
    ap = argparse.ArgumentParser(description="Read-only ECHONET Lite discovery for ECO ONE")
    ap.add_argument(
        "--target",
        default=os.environ.get("RINAI_TARGET_IP", "192.0.2.30"),
        help="Target IP (default: $RINAI_TARGET_IP or 192.0.2.30)",
    )
    ap.add_argument(
        "--bind-ip",
        default=os.environ.get("RINAI_BIND_IP", "192.0.2.42"),
        help="Local bind IP (default: $RINAI_BIND_IP or 192.0.2.42; avoid 0.0.0.0 if another daemon uses 3610)",
    )
    ap.add_argument("--port", type=int, default=ECHONET_PORT, help="Local UDP port (default: 3610)")
    args = ap.parse_args()

    with EchonetClient(bind_ip=args.bind_ip, local_ip=args.bind_ip, port=args.port) as client:
        node_props = client.get_properties(
            args.target,
            NODE_PROFILE_EOJ,
            [0x80, 0x82, 0x83, 0x8A, 0x9D, 0x9E, 0x9F, 0xD3, 0xD4, 0xD6, 0xD7],
        )
        print(f"=== Node Profile ({format_eoj(NODE_PROFILE_EOJ)}) ===")
        for epc, edt in node_props.items():
            print(f"  0x{epc:02X}: {edt.hex().upper() if edt is not None else 'NONE'}")

        d6 = node_props.get(0xD6)
        instances = []
        if d6:
            cnt = d6[0]
            for i in range(cnt):
                instances.append(tuple(d6[1 + 3 * i : 1 + 3 * (i + 1)]))

        for eoj in instances:
            print(f"\n=== EOJ {format_eoj(eoj)} ===")
            maps = client.get_properties(args.target, eoj, [0x9D, 0x9E, 0x9F])
            get_map = decode_property_map(maps[0x9F]) if maps.get(0x9F) else []
            set_map = decode_property_map(maps[0x9E]) if maps.get(0x9E) else []
            anno_map = decode_property_map(maps[0x9D]) if maps.get(0x9D) else []
            print(f"  ANNO ({len(anno_map)}): {[f'0x{x:02X}' for x in anno_map]}")
            print(f"  SET  ({len(set_map)}): {[f'0x{x:02X}' for x in set_map]}")
            print(f"  GET  ({len(get_map)}): {[f'0x{x:02X}' for x in get_map]}")
            for epc in get_map:
                if epc in (0x9D, 0x9E, 0x9F):
                    continue
                val = client.get_property(args.target, eoj, epc)
                print(f"    0x{epc:02X}: {val.hex().upper() if val is not None else 'NONE'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
