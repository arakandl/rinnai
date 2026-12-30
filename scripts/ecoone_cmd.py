#!/usr/bin/env python3
"""Zero-dependency CLI wrapper for the local Rinnai ECO ONE REST API."""

from __future__ import annotations

import argparse
import json
import os
import sys
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

DEFAULT_API_URL = "http://127.0.0.1:8101"

QUEUE_STATUS_JA = {
    "pending": "待機中",
    "executed": "実行済",
    "cancelled": "取消済",
    "expired": "期限切れ",
    "failed": "失敗",
}


def _parse_bool(val: str) -> bool:
    low = val.strip().lower()
    if low in ("true", "1", "yes", "on"):
        return True
    if low in ("false", "0", "no", "off"):
        return False
    raise argparse.ArgumentTypeError(f"Boolean expected (true/false), got {val!r}")


def _parse_json_obj(raw: str, name: str) -> dict[str, Any]:
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError(f"{name} must be a JSON object")
    return data


def _api_request(
    base_url: str,
    method: str,
    path: str,
    *,
    query: dict[str, Any] | None = None,
    payload: dict[str, Any] | None = None,
    timeout: float = 10.0,
) -> Any:
    url = base_url.rstrip("/") + path
    if query:
        filtered = {k: v for k, v in query.items() if v is not None}
        if filtered:
            url += "?" + urlencode(filtered)
    data = None
    headers: dict[str, str] = {}
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = Request(url, data=data, headers=headers, method=method)
    try:
        with urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8")
            return json.loads(raw) if raw else {}
    except HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        detail = raw
        try:
            err_obj = json.loads(raw)
            detail = str(err_obj.get("error") or err_obj.get("detail") or raw)
        except json.JSONDecodeError:
            pass
        raise RuntimeError(f"HTTP {exc.code}: {detail}") from exc
    except URLError as exc:
        raise RuntimeError(f"Connection failed ({url}): {exc.reason}") from exc


def _print_json(data: Any) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2))


def _on_off_ja(val: Any) -> str:
    if val is True:
        return "ON"
    if val is False:
        return "OFF"
    return "--"


def _fmt_status(data: dict[str, Any]) -> str:
    t = data.get("telemetry") or {}
    away = data.get("away_mode") or {}
    pending = data.get("pending_queue") or []
    td = (data.get("today_summary") or {}).get("today") or {}
    lines = [
        f"状態: {'オンライン' if data.get('online') else 'オフライン'} ({data.get('target_ip')}) 最終取得: {data.get('last_poll_at') or '--'}",
        f"タンク残湯量: {t.get('remaining_water_l', '--')} / {t.get('tank_capacity_l', '--')} L | 沸き上げ中: {_on_off_ja(t.get('boiling_on'))} | 給湯中: {_on_off_ja(t.get('supplying_on'))}",
        f"沸き上げ設定: {t.get('boil_auto_label') or '--'} | 太陽光連携: {t.get('pv_linkage_label') or '--'} ({t.get('pv_start_hhmm') or '--'}-{t.get('pv_end_hhmm') or '--'}) | 補助熱源: {_on_off_ja(t.get('aux_mode_on'))}",
        f"給湯器電源: {_on_off_ja(t.get('heater_op_on'))} | 給湯温度: {t.get('hot_water_temp_c', '--')}℃ | 風呂温度: {t.get('bath_temp_c', '--')}℃ | 風呂湯量: {t.get('bath_volume_l', '--')} L",
        f"ふろ状態: {t.get('bath_status_label') or '--'} | 風呂自動: {_on_off_ja(t.get('bath_auto_on'))} | 追い焚き: {_on_off_ja(t.get('bath_reheat_on'))} | タイマ: {_on_off_ja(t.get('bath_timer_on'))} ({t.get('bath_timer_hhmm') or '--'})",
        f"ガス燃焼(給湯/ふろ): {_on_off_ja(t.get('burner_on'))} / {_on_off_ja(t.get('bath_burner_on'))} | 異常(HP/給湯): {_on_off_ja(t.get('hybrid_fault'))} / {_on_off_ja(t.get('heater_fault'))}",
        f"留守番モード (本体): {_on_off_ja(t.get('rusuban_on'))} | API管理: {'有効' if away.get('enabled') else '無効'}" + (f" (維持={'ON' if away.get('keep_stopped') else 'OFF'}, 開始={away.get('since')})" if away.get("enabled") else ""),
    ]
    if td:
        e_str = f"{td['elec_wh']/1000:.2f} kWh" if td.get("elec_wh") is not None else "--"
        w_str = f"{td['water_l']} L" if td.get("water_l") is not None else "--"
        g_str = f"{td['gas_l']/1000:.3f} m³" if td.get("gas_l") is not None else "--"
        lines.append(f"本日使用量 ({td.get('date_str', '--')}): 電力 {e_str} / 湯量 {w_str} / ガス {g_str}")
    if pending:
        lines.append(f"待機中予約: {len(pending)}件")
        for item in pending[:5]:
            lines.append(f"  - #{item['id']} [{item.get('not_before') or '即時'}] {item['label']}")
    return "\n".join(lines)


def _fmt_queue_list(items: list[dict[str, Any]]) -> str:
    if not items:
        return "予約コマンドはありません。"
    lines = []
    for it in items:
        st = QUEUE_STATUS_JA.get(it["status"], it["status"])
        when = it.get("not_before") or "即時"
        cond = it.get("conditions") or {}
        cond_s = f" 条件={json.dumps(cond, ensure_ascii=False)}" if cond else ""
        lines.append(f"#{it['id']} [{st}] {when} | {it['label']} ({it['action']} {json.dumps(it['params'], ensure_ascii=False)}){cond_s}")
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Rinnai ECO ONE local API CLI")
    p.add_argument(
        "--url",
        default=os.environ.get("RINAI_API_URL", DEFAULT_API_URL),
        help=f"API base URL (default: {DEFAULT_API_URL})",
    )
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("status", help="Show current ECO ONE status")
    s.add_argument("--json", action="store_true")

    h = sub.add_parser("history", help="Show meter history")
    h.add_argument("--granularity", choices=("hourly", "daily", "monthly"), default="hourly")
    h.add_argument("--limit", type=int, default=24)
    h.add_argument("--json", action="store_true")

    ev = sub.add_parser("events", help="Show state transition events")
    ev.add_argument("--limit", type=int, default=20)
    ev.add_argument("--json", action="store_true")

    lg = sub.add_parser("logs", help="Show control logs")
    lg.add_argument("--limit", type=int, default=20)
    lg.add_argument("--json", action="store_true")

    dg = sub.add_parser("diagnostics", help="Show raw diagnostics snapshot")
    dg.add_argument("--json", action="store_true")

    b = sub.add_parser("bath", help="Control bath auto (fill/keep warm)")
    b.add_argument("state", choices=("on", "off"))

    rh = sub.add_parser("reheat", help="Control bath reheat")
    rh.add_argument("state", choices=("on", "off"))

    tm = sub.add_parser("timer", help="Control bath ON timer")
    tm.add_argument("state", choices=("on", "off"))
    tm.add_argument("--time", dest="hhmm", default=None, help="Timer HH:MM")

    bo = sub.add_parser("boil", help="Control boil auto setting (02A601:0xB0)")
    bo.add_argument("mode", choices=("auto", "manual", "stop"))

    pv = sub.add_parser("pv", help="Control PV linkage mode/window (02A601:0xB8/0xB9)")
    pv.add_argument("mode", choices=("off", "self_consumption", "sell_priority", "economy"))
    pv.add_argument("--start", default=None, help="Window start HH:MM")
    pv.add_argument("--end", default=None, help="Window end HH:MM")

    aux = sub.add_parser("aux", help="Control auxiliary heat mode (02A601:0xB6)")
    aux.add_argument("state", choices=("on", "off"))

    aw = sub.add_parser("away", help="Enable/disable native 01 留守番モード (0F0201:0xE1)")
    aw.add_argument("state", choices=("on", "off"))
    aw.add_argument("--keep-stopped", type=_parse_bool, default=False)
    aw.add_argument("--reason", default=None)

    pw = sub.add_parser("power", help="Control water heater power (027201:0x80)")
    pw.add_argument("state", choices=("on", "off"))
    pw.add_argument("--confirm", action="store_true", help="Required for power off")

    sub.add_parser("sync-history", help="Trigger immediate meter history sync")
    sub.add_parser("refresh-diagnostics", help="Capture fresh read-only raw EPC diagnostics snapshot")

    q = sub.add_parser("queue", help="Manage queued commands")
    qsub = q.add_subparsers(dest="qcmd", required=True)
    ql = qsub.add_parser("list", help="List queued commands")
    ql.add_argument("--status", choices=("pending", "executed", "cancelled", "expired", "failed"), default=None)
    ql.add_argument("--limit", type=int, default=30)
    ql.add_argument("--json", action="store_true")

    qa = qsub.add_parser("add", help="Add queued command")
    qa.add_argument("--label", required=True)
    qa.add_argument("--action", required=True)
    qa.add_argument("--params", required=True, help="JSON object")
    qa.add_argument("--not-before", default=None)
    qa.add_argument("--expires-at", default=None)
    qa.add_argument("--conditions", default=None, help="JSON object")

    qc = qsub.add_parser("cancel", help="Cancel pending queued command")
    qc.add_argument("id", type=int)
    return p


def main() -> int:
    args = build_parser().parse_args()
    url = args.url

    try:
        if args.cmd == "status":
            data = _api_request(url, "GET", "/api/status")
            _print_json(data) if args.json else print(_fmt_status(data))
            return 0
        if args.cmd == "history":
            data = _api_request(url, "GET", "/api/history", query={"granularity": args.granularity, "limit": args.limit})
            if args.json:
                _print_json(data)
            else:
                for it in data.get("items") or []:
                    key = f"{it['date_str']} {it['hour']:02d}:00" if args.granularity == "hourly" else it.get("date_str") or it.get("month_str")
                    ew = f"{it['elec_wh']/1000:.2f}kWh" if it.get("elec_wh") is not None else "--"
                    wl = f"{it['water_l']}L" if it.get("water_l") is not None else "--"
                    gl = f"{it['gas_l']/1000:.3f}m³" if it.get("gas_l") is not None else "--"
                    print(f"{key} | 電力 {ew} | 湯量 {wl} | ガス {gl}")
            return 0
        if args.cmd == "events":
            data = _api_request(url, "GET", "/api/events", query={"limit": args.limit})
            if args.json:
                _print_json(data)
            else:
                for it in data.get("items") or []:
                    print(f"{it['ts_iso']} | {it['category']}.{it['field']}: {it['old_val']} -> {it['new_val']}")
            return 0
        if args.cmd == "logs":
            data = _api_request(url, "GET", "/api/logs", query={"limit": args.limit})
            if args.json:
                _print_json(data)
            else:
                for it in data.get("items") or []:
                    print(f"{it['ts_iso']} | {'OK' if it['ok'] else 'NG'} | {it['source']} | {it['action']} ({it.get('eoj')}:{it.get('epc')}={it.get('edt_hex')})")
            return 0
        if args.cmd == "diagnostics":
            data = _api_request(url, "GET", "/api/diagnostics")
            _print_json(data)
            return 0
        if args.cmd == "bath":
            res = _api_request(url, "POST", "/api/control/bath-auto", payload={"enabled": args.state == "on"})
            _print_json(res)
            return 0
        if args.cmd == "reheat":
            res = _api_request(url, "POST", "/api/control/bath-reheat", payload={"enabled": args.state == "on"})
            _print_json(res)
            return 0
        if args.cmd == "timer":
            body: dict[str, Any] = {"enabled": args.state == "on"}
            if args.hhmm:
                body["time"] = args.hhmm
            res = _api_request(url, "POST", "/api/control/bath-timer", payload=body)
            _print_json(res)
            return 0
        if args.cmd == "boil":
            res = _api_request(url, "POST", "/api/control/boil-mode", payload={"mode": args.mode})
            _print_json(res)
            return 0
        if args.cmd == "pv":
            body = {"mode": args.mode}
            if args.start or args.end:
                body["start"] = args.start
                body["end"] = args.end
            res = _api_request(url, "POST", "/api/control/pv-linkage", payload=body)
            _print_json(res)
            return 0
        if args.cmd == "aux":
            res = _api_request(url, "POST", "/api/control/aux-heat", payload={"enabled": args.state == "on"})
            _print_json(res)
            return 0
        if args.cmd == "away":
            body = {"enabled": args.state == "on", "keep_stopped": args.keep_stopped}
            if args.reason is not None:
                body["reason"] = args.reason
            res = _api_request(url, "POST", "/api/control/away-mode", payload=body)
            _print_json(res)
            return 0
        if args.cmd == "power":
            res = _api_request(url, "POST", "/api/control/heater-power", payload={"enabled": args.state == "on", "confirm": bool(args.confirm)})
            _print_json(res)
            return 0
        if args.cmd == "sync-history":
            res = _api_request(url, "POST", "/api/control/sync-history", payload={}, timeout=30.0)
            _print_json(res)
            return 0
        if args.cmd == "refresh-diagnostics":
            res = _api_request(url, "POST", "/api/control/refresh-diagnostics", payload={}, timeout=30.0)
            _print_json(res)
            return 0
        if args.cmd == "queue":
            if args.qcmd == "list":
                data = _api_request(url, "GET", "/api/queue", query={"status": args.status, "limit": args.limit})
                _print_json(data) if args.json else print(_fmt_queue_list(data.get("items") or []))
                return 0
            if args.qcmd == "add":
                body = {
                    "label": args.label,
                    "action": args.action,
                    "params": _parse_json_obj(args.params, "--params"),
                    "not_before": args.not_before,
                    "expires_at": args.expires_at,
                    "conditions": _parse_json_obj(args.conditions, "--conditions") if args.conditions else {},
                }
                res = _api_request(url, "POST", "/api/queue", payload=body)
                _print_json(res)
                return 0
            if args.qcmd == "cancel":
                res = _api_request(url, "DELETE", f"/api/queue/{args.id}")
                _print_json(res)
                return 0
    except Exception as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
