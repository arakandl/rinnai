"""ECO ONE polling daemon, diagnostics, away-mode keeper, control dispatcher, and queue engine."""

from __future__ import annotations

import json
import logging
import threading
import time
from typing import Any
from urllib.error import URLError
from urllib.request import urlopen

from rinai_el import (
    ALL_ECOONE_EOJS,
    ELECTRIC_METER_POLL_EPCS,
    EOJ,
    EOJ_ELECTRIC_METER,
    EOJ_GAS_METER,
    EOJ_HYBRID_HEATER,
    EOJ_LABELS_JA,
    EOJ_VENDOR_0F02,
    EOJ_WATER_HEATER,
    EOJ_WATER_METER,
    GAS_METER_POLL_EPCS,
    HEATER_POLL_EPCS,
    HYBRID_POLL_EPCS,
    VENDOR_0F02_POLL_EPCS,
    WATER_METER_POLL_EPCS,
    EchonetClient,
    decode_daily_history,
    decode_heater_props,
    decode_hourly_history,
    decode_hybrid_props,
    decode_meter_cumulative,
    decode_monthly_history,
    decode_property_map,
    decode_vendor_0f02_props,
    encode_boil_mode,
    encode_hhmm,
    encode_hhmm_range,
    encode_on_off_41_42,
    encode_op_status_30_31,
    encode_pv_mode,
    encode_rusuban_30_31,
    format_eoj,
)

from .config import AppConfig
from .db import DEFAULT_AWAY_MODE, RinaiDB, now_iso, now_jst

logger = logging.getLogger(__name__)

TRACKED_EVENT_FIELDS = (
    ("hybrid", "boiling_on"),
    ("hybrid", "supplying_on"),
    ("hybrid", "boil_auto_code"),
    ("hybrid", "pv_mode_code"),
    ("hybrid", "aux_mode_on"),
    ("hybrid", "rusuban_on"),
    ("hybrid", "hybrid_fault"),
    ("heater", "heater_op_on"),
    ("heater", "burner_on"),
    ("heater", "bath_burner_on"),
    ("heater", "bath_status_code"),
    ("heater", "bath_auto_on"),
    ("heater", "bath_reheat_on"),
    ("heater", "bath_timer_on"),
    ("heater", "heater_fault"),
)

# (eoj, epc, table_kind, column_name, scale)
HISTORY_SYNC_SPECS: tuple[tuple[EOJ, int, str, str, float], ...] = (
    (EOJ_ELECTRIC_METER, 0xF3, "hourly", "elec_wh", 10.0),
    (EOJ_ELECTRIC_METER, 0xF4, "daily", "elec_wh", 10.0),
    (EOJ_ELECTRIC_METER, 0xF5, "monthly", "elec_wh", 10.0),
    (EOJ_WATER_METER, 0xF3, "hourly", "water_l", 1.0),
    (EOJ_WATER_METER, 0xF4, "daily", "water_l", 1.0),
    (EOJ_WATER_METER, 0xF5, "monthly", "water_l", 1.0),
    (EOJ_GAS_METER, 0xF3, "hourly", "gas_l", 1.0),
    (EOJ_GAS_METER, 0xF4, "daily", "gas_l", 1.0),
    (EOJ_GAS_METER, 0xF5, "monthly", "gas_l", 1.0),
    (EOJ_GAS_METER, 0xF6, "hourly", "gas_bath_l", 1.0),
    (EOJ_GAS_METER, 0xF7, "daily", "gas_bath_l", 1.0),
    (EOJ_GAS_METER, 0xF8, "monthly", "gas_bath_l", 1.0),
)


class RinaiController:
    """Coordinates ECHONET Lite polling, SQLite persistence, away-mode keeper, and queue execution."""

    def __init__(self, config: AppConfig, db: RinaiDB, client: EchonetClient) -> None:
        self.config = config
        self.db = db
        self.client = client
        self._state_lock = threading.RLock()
        self._stop_event = threading.Event()
        self._poll_thread: threading.Thread | None = None
        self._queue_thread: threading.Thread | None = None
        self._online = False
        self._last_error: str | None = None
        self._last_poll_at: str | None = None
        self._latest_snapshot: dict[str, Any] | None = None
        self._prev_event_state: dict[str, Any] | None = None
        self._last_history_sync_mono = 0.0

    def start(self) -> None:
        if self._poll_thread is not None and self._poll_thread.is_alive():
            return
        self._stop_event.clear()
        self.client.open()
        self._poll_thread = threading.Thread(target=self._poll_loop, name="rinai-poller", daemon=True)
        self._queue_thread = threading.Thread(target=self._queue_loop, name="rinai-queue", daemon=True)
        self._poll_thread.start()
        self._queue_thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._poll_thread is not None:
            self._poll_thread.join(timeout=5.0)
            self._poll_thread = None
        if self._queue_thread is not None:
            self._queue_thread.join(timeout=5.0)
            self._queue_thread = None
        self.client.close()

    def _fetch_nichicon_context(self) -> dict[str, Any]:
        url = (self.config.nichicon_api_url or "").strip()
        if not url:
            return {}
        try:
            with urlopen(url.rstrip("/") + "/api/status", timeout=1.0) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            tel = data.get("telemetry") or {}
            return {
                "ext_pv_w": tel.get("total_pv_w"),
                "ext_grid_w": tel.get("grid_w"),
                "ext_batt_soc": tel.get("batt_soc"),
                "ext_ev_soc": tel.get("ev_soc"),
            }
        except (URLError, TimeoutError, OSError, json.JSONDecodeError, ValueError):
            return {}

    def poll_once(self) -> dict[str, Any] | None:
        """Read current state from ECO ONE, persist telemetry, log transitions, enforce away keeper."""
        target = self.config.target_ip
        try:
            raw_hybrid = self.client.get_properties(target, EOJ_HYBRID_HEATER, HYBRID_POLL_EPCS)
            raw_heater = self.client.get_properties(target, EOJ_WATER_HEATER, HEATER_POLL_EPCS)
            raw_elec = self.client.get_properties(target, EOJ_ELECTRIC_METER, ELECTRIC_METER_POLL_EPCS)
            raw_water = self.client.get_properties(target, EOJ_WATER_METER, WATER_METER_POLL_EPCS)
            raw_gas = self.client.get_properties(target, EOJ_GAS_METER, GAS_METER_POLL_EPCS)
            raw_0f02 = self.client.get_properties(target, EOJ_VENDOR_0F02, VENDOR_0F02_POLL_EPCS)
        except Exception as exc:
            with self._state_lock:
                self._online = False
                self._last_error = str(exc)
            logger.warning("ECO ONE poll exception: %s", exc)
            return None

        hybrid = decode_hybrid_props(raw_hybrid)
        heater = decode_heater_props(raw_heater)
        elec = decode_meter_cumulative(EOJ_ELECTRIC_METER, raw_elec)
        water = decode_meter_cumulative(EOJ_WATER_METER, raw_water)
        gas = decode_meter_cumulative(EOJ_GAS_METER, raw_gas)
        v0f02 = decode_vendor_0f02_props(raw_0f02)

        if hybrid.get("remaining_water_l") is None and heater.get("hot_water_temp_c") is None:
            with self._state_lock:
                self._online = False
                self._last_error = f"No response from ECO ONE ({target})"
            return None

        ts_epoch = time.time()
        ts_iso = now_iso()
        nichicon_ctx = self._fetch_nichicon_context()

        merged: dict[str, Any] = {
            "ts_epoch": ts_epoch,
            "ts_iso": ts_iso,
            **hybrid,
            **heater,
            **elec,
            **water,
            **gas,
            **v0f02,
            **nichicon_ctx,
        }

        row = self.db.insert_telemetry(merged)
        merged["delta_elec_wh"] = row.get("delta_elec_wh")
        merged["delta_water_l"] = row.get("delta_water_l")
        merged["delta_gas_l"] = row.get("delta_gas_l")
        merged["delta_remaining_l"] = row.get("delta_remaining_l")

        self._record_state_transitions(merged)

        with self._state_lock:
            self._online = True
            self._last_error = None
            self._last_poll_at = ts_iso
            self._latest_snapshot = merged

        # Away-mode keeper: ensure boil_auto remains stopped (0x43) if enabled
        self._enforce_away_keeper(merged)
        return merged

    def _record_state_transitions(self, snap: dict[str, Any]) -> None:
        current = {field: snap.get(field) for _cat, field in TRACKED_EVENT_FIELDS}
        with self._state_lock:
            prev = self._prev_event_state
            self._prev_event_state = current
        if prev is None:
            return
        for category, field in TRACKED_EVENT_FIELDS:
            old_val = prev.get(field)
            new_val = current.get(field)
            if old_val != new_val and new_val is not None:
                self.db.insert_event(
                    category=category,
                    field=field,
                    old_val=old_val,
                    new_val=new_val,
                    detail={"remaining_water_l": snap.get("remaining_water_l")},
                    ts_epoch=snap.get("ts_epoch"),
                    ts_iso=snap.get("ts_iso"),
                )

    def _enforce_away_keeper(self, snap: dict[str, Any]) -> None:
        away = self.get_away_mode()
        if not away.get("enabled") or not away.get("keep_stopped", False):
            return
        rusuban_on = snap.get("rusuban_on")
        if rusuban_on is False:
            logger.info("Away-mode keeper detected rusuban_on=False; restoring 0F0201:0xE1=0x31")
            try:
                res = self.client.set_property(
                    self.config.target_ip,
                    EOJ_VENDOR_0F02,
                    0xE1,
                    b"\x31",
                    verify_readback=True,
                )
                self.db.insert_control_log(
                    source="away_keeper",
                    action="away_mode_keep_stop",
                    ok=bool(res["ok"]),
                    eoj=res["eoj"],
                    epc=res["epc"],
                    edt_hex=res["sent_hex"],
                    esv=res["esv"],
                    readback_hex=res["readback_hex"],
                    detail=res,
                )
                self.db.insert_event(
                    category="away_keeper",
                    field="rusuban_on",
                    old_val=False,
                    new_val=True,
                    detail={"ok": res["ok"], "reason": "auto-restored during away mode"},
                )
                if res["ok"] and res.get("readback_hex") == "31":
                    with self._state_lock:
                        if self._latest_snapshot is not None:
                            self._latest_snapshot["rusuban_on"] = True
            except Exception as exc:
                self.db.insert_control_log(
                    source="away_keeper",
                    action="away_mode_keep_stop",
                    ok=False,
                    eoj=format_eoj(EOJ_VENDOR_0F02),
                    epc="0xE1",
                    edt_hex="31",
                    error=str(exc),
                )

    def sync_meter_history(self) -> dict[str, Any]:
        """Fetch Rinnai vendor meter histories (one EPC per UDP request) and upsert to SQLite."""
        target = self.config.target_ip
        summary: dict[str, int] = {}
        errors: list[str] = []

        for eoj, epc, kind, col, scale in HISTORY_SYNC_SPECS:
            key = f"{format_eoj(eoj)}:0x{epc:02X}"
            try:
                edt = self.client.get_property(target, eoj, epc, retries=2)
                if not edt:
                    errors.append(f"{key}: empty response")
                    continue
                if kind == "hourly":
                    recs = decode_hourly_history(edt, scale=scale)
                    cnt = self.db.upsert_meter_hourly(col, recs)
                elif kind == "daily":
                    recs = decode_daily_history(edt, scale=scale)
                    cnt = self.db.upsert_meter_daily(col, recs)
                elif kind == "monthly":
                    recs = decode_monthly_history(edt, scale=scale)
                    cnt = self.db.upsert_meter_monthly(col, recs)
                else:
                    continue
                summary[key] = cnt
            except Exception as exc:
                errors.append(f"{key}: {exc}")

        synced_at = now_iso()
        self.db.set_app_state("last_history_sync_at", synced_at)
        self._last_history_sync_mono = time.monotonic()
        return {"synced_at": synced_at, "upserted": summary, "errors": errors}

    def capture_diagnostics(self) -> dict[str, Any]:
        """Read-only snapshot of all 6 EOJ property maps and current raw EPC hex values."""
        target = self.config.target_ip
        objects: dict[str, Any] = {}
        for eoj in ALL_ECOONE_EOJS:
            eoj_str = format_eoj(eoj)
            maps = self.client.get_properties(target, eoj, [0x9D, 0x9E, 0x9F], retries=1)
            anno_map = decode_property_map(maps[0x9D]) if maps.get(0x9D) else []
            set_map = decode_property_map(maps[0x9E]) if maps.get(0x9E) else []
            get_map = decode_property_map(maps[0x9F]) if maps.get(0x9F) else []
            raw_props: dict[str, str | None] = {}
            for epc in get_map:
                if epc in (0x9D, 0x9E, 0x9F):
                    raw_props[f"0x{epc:02X}"] = maps[epc].hex().upper() if maps.get(epc) else None
                else:
                    val = self.client.get_property(target, eoj, epc, retries=1)
                    raw_props[f"0x{epc:02X}"] = val.hex().upper() if val is not None else None
            objects[eoj_str] = {
                "label": EOJ_LABELS_JA.get(eoj_str, eoj_str),
                "anno_map": [f"0x{x:02X}" for x in anno_map],
                "set_map": [f"0x{x:02X}" for x in set_map],
                "get_map": [f"0x{x:02X}" for x in get_map],
                "properties": raw_props,
            }
        snapshot = {"captured_at": now_iso(), "target_ip": target, "objects": objects}
        self.db.set_app_state("diagnostics_snapshot", snapshot)
        return snapshot

    def get_away_mode(self) -> dict[str, Any]:
        stored = self.db.get_app_state("away_mode", DEFAULT_AWAY_MODE)
        if not isinstance(stored, dict):
            return dict(DEFAULT_AWAY_MODE)
        return {**DEFAULT_AWAY_MODE, **stored}

    def get_status(self) -> dict[str, Any]:
        with self._state_lock:
            snap = dict(self._latest_snapshot) if self._latest_snapshot else None
            online = self._online
            last_error = self._last_error
            last_poll_at = self._last_poll_at
        return {
            "online": online,
            "last_error": last_error,
            "last_poll_at": last_poll_at,
            "target_ip": self.config.target_ip,
            "telemetry": snap,
            "away_mode": self.get_away_mode(),
            "pending_queue": self.db.list_queue_items(status="pending", limit=20),
            "today_summary": self.db.get_today_summary(),
            "stats": self.db.get_stats(),
        }

    def _run_set_and_log(
        self,
        *,
        source: str,
        action: str,
        deoj: EOJ,
        epc: int,
        edt: bytes,
        detail: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        try:
            res = self.client.set_property(
                self.config.target_ip,
                deoj,
                epc,
                edt,
                verify_readback=True,
            )
        except Exception as exc:
            self.db.insert_control_log(
                source=source,
                action=action,
                ok=False,
                eoj=format_eoj(deoj),
                epc=f"0x{epc:02X}",
                edt_hex=edt.hex().upper(),
                error=str(exc),
                detail=detail,
            )
            raise

        self.db.insert_control_log(
            source=source,
            action=action,
            ok=bool(res["ok"]),
            eoj=res["eoj"],
            epc=res["epc"],
            edt_hex=res["sent_hex"],
            esv=res["esv"],
            readback_hex=res["readback_hex"],
            detail={**(detail or {}), **res},
        )
        return res

    def _update_cached_field(self, updates: dict[str, Any]) -> None:
        with self._state_lock:
            if self._latest_snapshot is not None:
                self._latest_snapshot.update(updates)

    def execute_action(
        self,
        action: str,
        params: dict[str, Any],
        *,
        source: str = "api",
    ) -> dict[str, Any]:
        """Validate and execute one high-level ECO ONE control action."""
        if not isinstance(params, dict):
            raise ValueError("params must be a JSON object")

        if action == "bath_auto":
            if "enabled" not in params:
                raise ValueError("bath_auto requires boolean 'enabled'")
            enabled = bool(params["enabled"])
            res = self._run_set_and_log(
                source=source,
                action=action,
                deoj=EOJ_WATER_HEATER,
                epc=0xE3,
                edt=encode_on_off_41_42(enabled),
                detail={"enabled": enabled},
            )
            if res["ok"]:
                self._update_cached_field({"bath_auto_on": enabled})
            return {"action": action, "enabled": enabled, "result": res}

        if action == "bath_reheat":
            if "enabled" not in params:
                raise ValueError("bath_reheat requires boolean 'enabled'")
            enabled = bool(params["enabled"])
            res = self._run_set_and_log(
                source=source,
                action=action,
                deoj=EOJ_WATER_HEATER,
                epc=0xE4,
                edt=encode_on_off_41_42(enabled),
                detail={"enabled": enabled},
            )
            if res["ok"]:
                self._update_cached_field({"bath_reheat_on": enabled})
            return {"action": action, "enabled": enabled, "result": res}

        if action == "bath_timer":
            results: dict[str, Any] = {}
            if "time" in params and params["time"] is not None:
                hhmm = str(params["time"]).strip()
                edt_time = encode_hhmm(hhmm)
                r_time = self._run_set_and_log(
                    source=source,
                    action="bath_timer_time",
                    deoj=EOJ_WATER_HEATER,
                    epc=0x91,
                    edt=edt_time,
                    detail={"time": hhmm},
                )
                results["time"] = r_time
                if r_time["ok"]:
                    self._update_cached_field({"bath_timer_hhmm": hhmm})
            if "enabled" in params and params["enabled"] is not None:
                enabled = bool(params["enabled"])
                r_en = self._run_set_and_log(
                    source=source,
                    action="bath_timer",
                    deoj=EOJ_WATER_HEATER,
                    epc=0x90,
                    edt=encode_on_off_41_42(enabled),
                    detail={"enabled": enabled},
                )
                results["enabled"] = r_en
                if r_en["ok"]:
                    self._update_cached_field({"bath_timer_on": enabled})
            if not results:
                raise ValueError("bath_timer requires 'enabled' and/or 'time' (HH:MM)")
            ok_all = all(r["ok"] for r in results.values())
            return {"action": action, "ok": ok_all, "results": results}

        if action == "boil_mode":
            mode = str(params.get("mode", "")).strip()
            edt = encode_boil_mode(mode)
            res = self._run_set_and_log(
                source=source,
                action=action,
                deoj=EOJ_HYBRID_HEATER,
                epc=0xB0,
                edt=edt,
                detail={"mode": mode},
            )
            if res["ok"]:
                code = edt.hex().upper()
                label_map = {"41": ("auto", "自動沸き上げ"), "42": ("manual", "手動沸き上げ"), "43": ("stop", "手動沸き上げ停止")}
                name, label = label_map.get(code, (mode, mode))
                self._update_cached_field(
                    {"boil_auto_code": code, "boil_auto_setting": name, "boil_auto_label": label}
                )
            return {"action": action, "mode": mode, "result": res}

        if action == "pv_linkage":
            results = {}
            if "start" in params or "end" in params:
                if not params.get("start") or not params.get("end"):
                    raise ValueError("pv_linkage window requires both 'start' and 'end' (HH:MM)")
                start = str(params["start"]).strip()
                end = str(params["end"]).strip()
                edt_win = encode_hhmm_range(start, end)
                r_win = self._run_set_and_log(
                    source=source,
                    action="pv_linkage_window",
                    deoj=EOJ_HYBRID_HEATER,
                    epc=0xB9,
                    edt=edt_win,
                    detail={"start": start, "end": end},
                )
                results["window"] = r_win
                if r_win["ok"]:
                    self._update_cached_field({"pv_start_hhmm": start, "pv_end_hhmm": end})
            if "mode" in params and params["mode"] is not None:
                mode = str(params["mode"]).strip()
                edt_mode = encode_pv_mode(mode)
                r_mode = self._run_set_and_log(
                    source=source,
                    action="pv_linkage",
                    deoj=EOJ_HYBRID_HEATER,
                    epc=0xB8,
                    edt=edt_mode,
                    detail={"mode": mode},
                )
                results["mode"] = r_mode
                if r_mode["ok"]:
                    code = edt_mode.hex().upper()
                    pv_labels = {
                        "41": ("off", "モード切"),
                        "42": ("self_consumption", "自家消費"),
                        "43": ("sell_priority", "売電優先"),
                        "44": ("economy", "経済"),
                    }
                    name, label = pv_labels.get(code, (mode, mode))
                    self._update_cached_field(
                        {"pv_mode_code": code, "pv_linkage_mode": name, "pv_linkage_label": label}
                    )
            if not results:
                raise ValueError("pv_linkage requires 'mode' and/or 'start'+'end'")
            ok_all = all(r["ok"] for r in results.values())
            return {"action": action, "ok": ok_all, "results": results}

        if action == "aux_heat_mode":
            if "enabled" not in params:
                raise ValueError("aux_heat_mode requires boolean 'enabled'")
            enabled = bool(params["enabled"])
            res = self._run_set_and_log(
                source=source,
                action=action,
                deoj=EOJ_HYBRID_HEATER,
                epc=0xB6,
                edt=encode_on_off_41_42(enabled),
                detail={"enabled": enabled},
            )
            if res["ok"]:
                self._update_cached_field({"aux_mode_on": enabled})
            return {"action": action, "enabled": enabled, "result": res}

        if action == "away_mode":
            if "enabled" not in params:
                raise ValueError("away_mode requires boolean 'enabled'")
            enabled = bool(params["enabled"])
            keep_stopped = bool(params.get("keep_stopped", False))
            reason = params.get("reason")
            target_edt = encode_rusuban_30_31(enabled)
            res = self._run_set_and_log(
                source=source,
                action=action,
                deoj=EOJ_VENDOR_0F02,
                epc=0xE1,
                edt=target_edt,
                detail={"enabled": enabled, "keep_stopped": keep_stopped, "reason": reason},
            )
            if res["ok"]:
                new_state = {
                    "enabled": enabled,
                    "keep_stopped": keep_stopped if enabled else False,
                    "since": now_iso() if enabled else None,
                    "reason": str(reason) if (enabled and reason is not None) else None,
                }
                self.db.set_app_state("away_mode", new_state)
                self._update_cached_field({"rusuban_on": enabled})
                self.db.insert_event(
                    category="away_mode",
                    field="enabled",
                    old_val=not enabled,
                    new_val=enabled,
                    detail=new_state,
                )
                return {"action": action, "away_mode": new_state, "result": res}
            return {"action": action, "ok": False, "result": res}

        if action == "heater_power":
            if "enabled" not in params:
                raise ValueError("heater_power requires boolean 'enabled'")
            enabled = bool(params["enabled"])
            if not enabled and not bool(params.get("confirm", False)):
                raise ValueError("heater_power off requires confirm=true")
            res = self._run_set_and_log(
                source=source,
                action=action,
                deoj=EOJ_WATER_HEATER,
                epc=0x80,
                edt=encode_op_status_30_31(enabled),
                detail={"enabled": enabled, "confirm": bool(params.get("confirm", False))},
            )
            if res["ok"]:
                self._update_cached_field({"heater_op_on": enabled})
            return {"action": action, "enabled": enabled, "result": res}

        raise ValueError(f"Unsupported action: {action!r}")

    def _eval_conditions(self, conditions: dict[str, Any], snap: dict[str, Any] | None) -> bool:
        if not conditions:
            return True
        if snap is None:
            return False
        for key, expected in conditions.items():
            if key == "remaining_hot_water_l_gte":
                val = snap.get("remaining_water_l")
                if val is None or float(val) < float(expected):
                    return False
            elif key == "remaining_hot_water_l_lte":
                val = snap.get("remaining_water_l")
                if val is None or float(val) > float(expected):
                    return False
            elif key == "boiling":
                if snap.get("boiling_on") is None or bool(snap["boiling_on"]) != bool(expected):
                    return False
            elif key == "hot_water_supplying":
                if snap.get("supplying_on") is None or bool(snap["supplying_on"]) != bool(expected):
                    return False
            elif key == "bath_status":
                if snap.get("bath_status") != str(expected):
                    return False
            elif key == "boil_auto_setting":
                if snap.get("boil_auto_setting") != str(expected):
                    return False
            elif key == "pv_linkage_mode":
                if snap.get("pv_linkage_mode") != str(expected):
                    return False
            else:
                return False
        return True

    def process_queue_once(self) -> list[dict[str, Any]]:
        """Evaluate pending queued commands once (expire, check time/conditions, execute)."""
        now = time.time()
        handled: list[dict[str, Any]] = []
        pending = sorted(self.db.list_queue_items(status="pending", limit=200), key=lambda x: x["id"])
        with self._state_lock:
            snap = dict(self._latest_snapshot) if self._latest_snapshot else None

        for item in pending:
            item_id = int(item["id"])
            expires_epoch = item.get("expires_epoch")
            if expires_epoch is not None and now >= float(expires_epoch):
                self.db.update_queue_status(item_id, "expired", error="Expired before execution")
                handled.append({"id": item_id, "status": "expired"})
                continue

            not_before_epoch = item.get("not_before_epoch")
            if not_before_epoch is not None and now < float(not_before_epoch):
                continue

            conditions = item.get("conditions") or {}
            if not self._eval_conditions(conditions, snap):
                continue

            try:
                res = self.execute_action(
                    item["action"],
                    item["params"],
                    source=f"queue:{item_id}",
                )
                ok = True
                if "ok" in res:
                    ok = bool(res["ok"])
                elif "result" in res and isinstance(res["result"], dict):
                    ok = bool(res["result"].get("ok", False))
                if ok:
                    self.db.update_queue_status(item_id, "executed", result=res)
                    handled.append({"id": item_id, "status": "executed", "result": res})
                else:
                    self.db.update_queue_status(
                        item_id,
                        "failed",
                        result=res,
                        error="Device rejected command or timed out",
                    )
                    handled.append({"id": item_id, "status": "failed", "result": res})
            except Exception as exc:
                self.db.update_queue_status(item_id, "failed", error=str(exc))
                handled.append({"id": item_id, "status": "failed", "error": str(exc)})

        return handled

    def _maybe_run_daily_backup(self) -> None:
        now = now_jst()
        today_str = now.date().isoformat()
        last_date = self.db.get_app_state("last_backup_date")
        if last_date == today_str:
            return
        if (now.hour, now.minute) >= (3, 15) or last_date is None:
            try:
                path = self.db.backup_database(self.config.backup_dir, self.config.backup_keep_days)
                logger.info("SQLite backup created: %s", path)
            except Exception as exc:
                logger.warning("SQLite backup failed: %s", exc)

    def _poll_loop(self) -> None:
        # Initial poll, history sync, and diagnostics snapshot
        try:
            self.poll_once()
            if not self._stop_event.is_set():
                self.sync_meter_history()
            if not self._stop_event.is_set():
                self.capture_diagnostics()
        except Exception as exc:
            logger.warning("Initial sync error: %s", exc)

        while not self._stop_event.wait(self.config.poll_interval_sec):
            try:
                self.poll_once()
                if (
                    time.monotonic() - self._last_history_sync_mono
                    >= self.config.history_sync_interval_sec
                ):
                    self.sync_meter_history()
                self._maybe_run_daily_backup()
            except Exception as exc:
                logger.warning("Poll loop error: %s", exc)

    def _queue_loop(self) -> None:
        while not self._stop_event.wait(self.config.queue_tick_sec):
            try:
                self.process_queue_once()
            except Exception as exc:
                logger.warning("Queue loop error: %s", exc)
