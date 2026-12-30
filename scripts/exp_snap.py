#!/usr/bin/env python3
"""Save and diff read-only ECO ONE EPC snapshots via the local loopback API."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
from urllib.request import Request, urlopen

DEFAULT_API_URL = "http://127.0.0.1:8101"
SNAP_DIR = Path(__file__).resolve().parents[1] / "data" / "exp_snaps"

# Meter cumulative/history EPCs that change naturally over time
NOISY_EPCS = {
    ("02A601", "0x85"),
    ("028001", "0xE0"),
    ("028001", "0xF3"),
    ("028001", "0xF4"),
    ("028001", "0xF5"),
    ("028101", "0xE0"),
    ("028101", "0xF3"),
    ("028101", "0xF4"),
    ("028101", "0xF5"),
    ("028201", "0xE0"),
    ("028201", "0xF3"),
    ("028201", "0xF4"),
    ("028201", "0xF5"),
    ("028201", "0xF6"),
    ("028201", "0xF7"),
    ("028201", "0xF8"),
}

EOJ_ORDER = ("02A601", "027201", "0F0201", "028001", "028101", "028201")


def _refresh_diagnostics(base_url: str) -> dict:
    url = base_url.rstrip("/") + "/api/control/refresh-diagnostics"
    req = Request(url, data=b"{}", headers={"Content-Type": "application/json"}, method="POST")
    with urlopen(req, timeout=30.0) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _snap_path(name: str) -> Path:
    safe = name.strip()
    if not safe or "/" in safe or ".." in safe:
        raise ValueError(f"Invalid snapshot name: {name!r}")
    return SNAP_DIR / f"{safe}.json"


def cmd_save(name: str, base_url: str) -> int:
    SNAP_DIR.mkdir(parents=True, exist_ok=True)
    snap = _refresh_diagnostics(base_url)
    path = _snap_path(name)
    path.write_text(json.dumps(snap, ensure_ascii=False, indent=2), encoding="utf-8")
    objs = snap.get("objects") or {}
    counts = {k: len((objs.get(k) or {}).get("properties") or {}) for k in objs}
    print(f"Saved: {path}")
    print(f"Captured at: {snap.get('captured_at')}")
    print(f"EOJ EPC counts: {counts}")
    return 0


def cmd_diff(before_name: str, after_name: str, *, include_meters: bool) -> int:
    p1 = _snap_path(before_name)
    p2 = _snap_path(after_name)
    s1 = json.loads(p1.read_text(encoding="utf-8"))
    s2 = json.loads(p2.read_text(encoding="utf-8"))
    o1 = s1.get("objects") or {}
    o2 = s2.get("objects") or {}

    print(f"DIFF: {before_name} ({s1.get('captured_at')}) -> {after_name} ({s2.get('captured_at')})")
    all_eojs = list(EOJ_ORDER) + [k for k in sorted(set(o1) | set(o2)) if k not in EOJ_ORDER]
    total_changes = 0
    for eoj in all_eojs:
        props1 = (o1.get(eoj) or {}).get("properties") or {}
        props2 = (o2.get(eoj) or {}).get("properties") or {}
        keys = sorted(set(props1) | set(props2))
        diffs = []
        for epc in keys:
            if not include_meters and (eoj, epc) in NOISY_EPCS:
                continue
            v1 = props1.get(epc)
            v2 = props2.get(epc)
            if v1 != v2:
                diffs.append((epc, v1, v2))
        if diffs:
            label = (o2.get(eoj) or o1.get(eoj) or {}).get("label", eoj)
            print(f"\n[{eoj}] {label} ({len(diffs)} changes)")
            for epc, v1, v2 in diffs:
                print(f"  {epc}: {v1} -> {v2}")
            total_changes += len(diffs)
    if total_changes == 0:
        print("\n(No differences detected)")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="Save and diff read-only ECO ONE EPC snapshots")
    ap.add_argument("--url", default=os.environ.get("RINAI_API_URL", DEFAULT_API_URL))
    sub = ap.add_subparsers(dest="cmd", required=True)

    ps = sub.add_parser("save", help="Refresh diagnostics and save snapshot")
    ps.add_argument("name")

    pd = sub.add_parser("diff", help="Show EPC diffs between two saved snapshots")
    pd.add_argument("before")
    pd.add_argument("after")
    pd.add_argument("--include-meters", action="store_true", help="Include cumulative/history meter EPCs")

    args = ap.parse_args()
    if args.cmd == "save":
        return cmd_save(args.name, args.url)
    if args.cmd == "diff":
        return cmd_diff(args.before, args.after, include_meters=args.include_meters)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
