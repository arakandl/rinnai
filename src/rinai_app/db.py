"""SQLite WAL storage, meter history upserts, state events, command queue, and backups."""

from __future__ import annotations

import csv
from datetime import datetime, timedelta, timezone
import io
import json
from pathlib import Path
import sqlite3
import threading
import time
from typing import Any

JST = timezone(timedelta(hours=9))

QUEUE_ALLOWED_ACTIONS = {
    "bath_auto",
    "bath_reheat",
    "bath_timer",
    "boil_mode",
    "pv_linkage",
    "aux_heat_mode",
    "away_mode",
    "heater_power",
}

QUEUE_ALLOWED_CONDITIONS = {
    "remaining_hot_water_l_gte",
    "remaining_hot_water_l_lte",
    "boiling",
    "hot_water_supplying",
    "bath_status",
    "boil_auto_setting",
    "pv_linkage_mode",
}

TELEMETRY_COLUMNS = (
    "ts_epoch",
    "ts_iso",
    "hybrid_op_on",
    "hybrid_fault",
    "electric_cum_wh",
    "boil_auto_code",
    "boiling_on",
    "aux_mode_on",
    "pv_mode_code",
    "pv_start_hhmm",
    "pv_end_hhmm",
    "supplying_on",
    "remaining_water_l",
    "tank_capacity_l",
    "rusuban_on",
    "heater_op_on",
    "heater_fault",
    "fault_desc_hex",
    "burner_on",
    "hot_water_temp_c",
    "bath_temp_c",
    "bath_burner_on",
    "bath_auto_on",
    "bath_reheat_on",
    "bath_volume_l",
    "bath_volume_level",
    "bath_status_code",
    "bath_timer_on",
    "bath_timer_hhmm",
    "meter_elec_kwh",
    "meter_water_l",
    "meter_gas_m3",
    "delta_elec_wh",
    "delta_water_l",
    "delta_gas_l",
    "delta_remaining_l",
    "ext_pv_w",
    "ext_grid_w",
    "ext_batt_soc",
    "ext_ev_soc",
)

DEFAULT_AWAY_MODE: dict[str, Any] = {
    "enabled": False,
    "keep_stopped": False,
    "since": None,
    "reason": None,
}


def now_jst() -> datetime:
    return datetime.now(timezone.utc).astimezone(JST)


def now_iso() -> str:
    return now_jst().isoformat(timespec="seconds")


def parse_iso_epoch(value: str | None) -> float | None:
    if value is None or value == "":
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=JST)
    return dt.timestamp()


def _bool_to_int(val: Any) -> int | None:
    if val is None:
        return None
    return 1 if bool(val) else 0


class RinaiDB:
    """Thread-safe SQLite WAL database for ECO ONE telemetry, history, and queue."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(
            str(self.db_path),
            timeout=10.0,
            check_same_thread=False,
        )
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA synchronous=NORMAL")
            self._conn.execute("PRAGMA busy_timeout=5000")
            self._init_schema()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def _init_schema(self) -> None:
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS telemetry (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts_epoch REAL NOT NULL,
                ts_iso TEXT NOT NULL,
                hybrid_op_on INTEGER,
                hybrid_fault INTEGER,
                electric_cum_wh INTEGER,
                boil_auto_code TEXT,
                boiling_on INTEGER,
                aux_mode_on INTEGER,
                pv_mode_code TEXT,
                pv_start_hhmm TEXT,
                pv_end_hhmm TEXT,
                supplying_on INTEGER,
                remaining_water_l INTEGER,
                tank_capacity_l INTEGER,
                rusuban_on INTEGER,
                heater_op_on INTEGER,
                heater_fault INTEGER,
                fault_desc_hex TEXT,
                burner_on INTEGER,
                hot_water_temp_c INTEGER,
                bath_temp_c INTEGER,
                bath_burner_on INTEGER,
                bath_auto_on INTEGER,
                bath_reheat_on INTEGER,
                bath_volume_l INTEGER,
                bath_volume_level INTEGER,
                bath_status_code TEXT,
                bath_timer_on INTEGER,
                bath_timer_hhmm TEXT,
                meter_elec_kwh REAL,
                meter_water_l INTEGER,
                meter_gas_m3 REAL,
                delta_elec_wh INTEGER,
                delta_water_l INTEGER,
                delta_gas_l INTEGER,
                delta_remaining_l INTEGER,
                ext_pv_w REAL,
                ext_grid_w REAL,
                ext_batt_soc REAL,
                ext_ev_soc REAL
            );
            CREATE INDEX IF NOT EXISTS idx_telemetry_ts ON telemetry(ts_epoch);

            CREATE TABLE IF NOT EXISTS meter_hourly (
                date_str TEXT NOT NULL,
                hour INTEGER NOT NULL,
                elec_wh INTEGER,
                water_l INTEGER,
                gas_l INTEGER,
                gas_bath_l INTEGER,
                updated_at TEXT NOT NULL,
                PRIMARY KEY (date_str, hour)
            );

            CREATE TABLE IF NOT EXISTS meter_daily (
                date_str TEXT PRIMARY KEY,
                elec_wh INTEGER,
                water_l INTEGER,
                gas_l INTEGER,
                gas_bath_l INTEGER,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS meter_monthly (
                month_str TEXT PRIMARY KEY,
                elec_wh INTEGER,
                water_l INTEGER,
                gas_l INTEGER,
                gas_bath_l INTEGER,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS state_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts_epoch REAL NOT NULL,
                ts_iso TEXT NOT NULL,
                category TEXT NOT NULL,
                field TEXT NOT NULL,
                old_val TEXT,
                new_val TEXT,
                detail_json TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_events_ts ON state_events(ts_epoch);

            CREATE TABLE IF NOT EXISTS command_queue (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                label TEXT NOT NULL,
                status TEXT NOT NULL,
                created_at TEXT NOT NULL,
                not_before TEXT,
                not_before_epoch REAL,
                expires_at TEXT,
                expires_epoch REAL,
                conditions_json TEXT,
                action TEXT NOT NULL,
                params_json TEXT NOT NULL,
                executed_at TEXT,
                result_json TEXT,
                error TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_queue_status ON command_queue(status);

            CREATE TABLE IF NOT EXISTS control_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts_epoch REAL NOT NULL,
                ts_iso TEXT NOT NULL,
                source TEXT NOT NULL,
                action TEXT NOT NULL,
                eoj TEXT,
                epc TEXT,
                edt_hex TEXT,
                ok INTEGER NOT NULL,
                esv TEXT,
                readback_hex TEXT,
                error TEXT,
                detail_json TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_control_log_ts ON control_log(ts_epoch);

            CREATE TABLE IF NOT EXISTS app_state (
                key TEXT PRIMARY KEY,
                value_json TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            """
        )
        # Safe additive migration for existing DBs created before rusuban_on was tracked
        cols = {
            row["name"]
            for row in self._conn.execute("PRAGMA table_info(telemetry)").fetchall()
        }
        if "rusuban_on" not in cols:
            self._conn.execute("ALTER TABLE telemetry ADD COLUMN rusuban_on INTEGER")
        self._conn.commit()

    def get_app_state(self, key: str, default: Any = None) -> Any:
        with self._lock:
            row = self._conn.execute(
                "SELECT value_json FROM app_state WHERE key = ?", (key,)
            ).fetchone()
            if row is None:
                return default
            try:
                return json.loads(row["value_json"])
            except json.JSONDecodeError:
                return default

    def set_app_state(self, key: str, value: Any) -> None:
        ts = now_iso()
        raw = json.dumps(value, ensure_ascii=False)
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO app_state (key, value_json, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json,
                                               updated_at = excluded.updated_at
                """,
                (key, raw, ts),
            )
            self._conn.commit()

    def get_latest_telemetry(self) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM telemetry ORDER BY ts_epoch DESC, id DESC LIMIT 1"
            ).fetchone()
            return dict(row) if row else None

    def insert_telemetry(self, sample: dict[str, Any]) -> dict[str, Any]:
        """Insert a telemetry row, computing non-negative cumulative deltas vs previous row."""
        with self._lock:
            prev = self.get_latest_telemetry()

            elec_wh = sample.get("electric_cum_wh")
            water_l = sample.get("meter_water_l")
            gas_m3 = sample.get("meter_gas_m3")
            rem_l = sample.get("remaining_water_l")

            delta_elec_wh: int | None = None
            delta_water_l: int | None = None
            delta_gas_l: int | None = None
            delta_rem_l: int | None = None

            if prev is not None:
                if elec_wh is not None and prev.get("electric_cum_wh") is not None:
                    diff = int(elec_wh) - int(prev["electric_cum_wh"])
                    delta_elec_wh = diff if diff >= 0 else None
                if water_l is not None and prev.get("meter_water_l") is not None:
                    diff = int(water_l) - int(prev["meter_water_l"])
                    delta_water_l = diff if diff >= 0 else None
                if gas_m3 is not None and prev.get("meter_gas_m3") is not None:
                    diff = int(round((float(gas_m3) - float(prev["meter_gas_m3"])) * 1000.0))
                    delta_gas_l = diff if diff >= 0 else None
                if rem_l is not None and prev.get("remaining_water_l") is not None:
                    delta_rem_l = int(rem_l) - int(prev["remaining_water_l"])

            ts_epoch = float(sample.get("ts_epoch") or time.time())
            ts_iso = str(sample.get("ts_iso") or now_iso())

            row: dict[str, Any] = {
                "ts_epoch": ts_epoch,
                "ts_iso": ts_iso,
                "hybrid_op_on": _bool_to_int(sample.get("hybrid_op_on")),
                "hybrid_fault": _bool_to_int(sample.get("hybrid_fault")),
                "electric_cum_wh": elec_wh,
                "boil_auto_code": sample.get("boil_auto_code"),
                "boiling_on": _bool_to_int(sample.get("boiling_on")),
                "aux_mode_on": _bool_to_int(sample.get("aux_mode_on")),
                "pv_mode_code": sample.get("pv_mode_code"),
                "pv_start_hhmm": sample.get("pv_start_hhmm"),
                "pv_end_hhmm": sample.get("pv_end_hhmm"),
                "supplying_on": _bool_to_int(sample.get("supplying_on")),
                "remaining_water_l": rem_l,
                "tank_capacity_l": sample.get("tank_capacity_l"),
                "rusuban_on": _bool_to_int(sample.get("rusuban_on")),
                "heater_op_on": _bool_to_int(sample.get("heater_op_on")),
                "heater_fault": _bool_to_int(sample.get("heater_fault")),
                "fault_desc_hex": sample.get("fault_desc_hex"),
                "burner_on": _bool_to_int(sample.get("burner_on")),
                "hot_water_temp_c": sample.get("hot_water_temp_c"),
                "bath_temp_c": sample.get("bath_temp_c"),
                "bath_burner_on": _bool_to_int(sample.get("bath_burner_on")),
                "bath_auto_on": _bool_to_int(sample.get("bath_auto_on")),
                "bath_reheat_on": _bool_to_int(sample.get("bath_reheat_on")),
                "bath_volume_l": sample.get("bath_volume_l"),
                "bath_volume_level": sample.get("bath_volume_level"),
                "bath_status_code": sample.get("bath_status_code"),
                "bath_timer_on": _bool_to_int(sample.get("bath_timer_on")),
                "bath_timer_hhmm": sample.get("bath_timer_hhmm"),
                "meter_elec_kwh": sample.get("meter_elec_kwh"),
                "meter_water_l": water_l,
                "meter_gas_m3": gas_m3,
                "delta_elec_wh": delta_elec_wh,
                "delta_water_l": delta_water_l,
                "delta_gas_l": delta_gas_l,
                "delta_remaining_l": delta_rem_l,
                "ext_pv_w": sample.get("ext_pv_w"),
                "ext_grid_w": sample.get("ext_grid_w"),
                "ext_batt_soc": sample.get("ext_batt_soc"),
                "ext_ev_soc": sample.get("ext_ev_soc"),
            }

            cols = ", ".join(TELEMETRY_COLUMNS)
            placeholders = ", ".join("?" for _ in TELEMETRY_COLUMNS)
            vals = [row[c] for c in TELEMETRY_COLUMNS]
            cur = self._conn.execute(
                f"INSERT INTO telemetry ({cols}) VALUES ({placeholders})", vals
            )
            self._conn.commit()
            row["id"] = cur.lastrowid
            return row

    def upsert_meter_hourly(self, field: str, records: list[dict[str, Any]]) -> int:
        if field not in ("elec_wh", "water_l", "gas_l", "gas_bath_l"):
            raise ValueError(f"Unsupported meter column: {field}")
        ts = now_iso()
        count = 0
        with self._lock:
            for rec in records:
                val = rec.get("value")
                if val is None:
                    continue
                self._conn.execute(
                    f"""
                    INSERT INTO meter_hourly (date_str, hour, {field}, updated_at)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(date_str, hour) DO UPDATE SET
                        {field} = excluded.{field},
                        updated_at = excluded.updated_at
                    """,
                    (rec["date_str"], int(rec["hour"]), int(val), ts),
                )
                count += 1
            self._conn.commit()
        return count

    def upsert_meter_daily(self, field: str, records: list[dict[str, Any]]) -> int:
        if field not in ("elec_wh", "water_l", "gas_l", "gas_bath_l"):
            raise ValueError(f"Unsupported meter column: {field}")
        ts = now_iso()
        count = 0
        with self._lock:
            for rec in records:
                val = rec.get("value")
                if val is None:
                    continue
                self._conn.execute(
                    f"""
                    INSERT INTO meter_daily (date_str, {field}, updated_at)
                    VALUES (?, ?, ?)
                    ON CONFLICT(date_str) DO UPDATE SET
                        {field} = excluded.{field},
                        updated_at = excluded.updated_at
                    """,
                    (rec["date_str"], int(val), ts),
                )
                count += 1
            self._conn.commit()
        return count

    def upsert_meter_monthly(self, field: str, records: list[dict[str, Any]]) -> int:
        if field not in ("elec_wh", "water_l", "gas_l", "gas_bath_l"):
            raise ValueError(f"Unsupported meter column: {field}")
        ts = now_iso()
        count = 0
        with self._lock:
            for rec in records:
                val = rec.get("value")
                if val is None:
                    continue
                self._conn.execute(
                    f"""
                    INSERT INTO meter_monthly (month_str, {field}, updated_at)
                    VALUES (?, ?, ?)
                    ON CONFLICT(month_str) DO UPDATE SET
                        {field} = excluded.{field},
                        updated_at = excluded.updated_at
                    """,
                    (rec["month_str"], int(val), ts),
                )
                count += 1
            self._conn.commit()
        return count

    def insert_event(
        self,
        category: str,
        field: str,
        old_val: Any,
        new_val: Any,
        detail: dict[str, Any] | None = None,
        *,
        ts_epoch: float | None = None,
        ts_iso: str | None = None,
    ) -> int:
        ep = float(ts_epoch if ts_epoch is not None else time.time())
        iso = ts_iso or now_iso()
        detail_json = json.dumps(detail, ensure_ascii=False) if detail is not None else None
        with self._lock:
            cur = self._conn.execute(
                """
                INSERT INTO state_events (ts_epoch, ts_iso, category, field, old_val, new_val, detail_json)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    ep,
                    iso,
                    category,
                    field,
                    None if old_val is None else str(old_val),
                    None if new_val is None else str(new_val),
                    detail_json,
                ),
            )
            self._conn.commit()
            return int(cur.lastrowid)

    def insert_control_log(
        self,
        *,
        source: str,
        action: str,
        ok: bool,
        eoj: str | None = None,
        epc: str | None = None,
        edt_hex: str | None = None,
        esv: str | None = None,
        readback_hex: str | None = None,
        error: str | None = None,
        detail: dict[str, Any] | None = None,
    ) -> int:
        detail_json = json.dumps(detail, ensure_ascii=False) if detail is not None else None
        with self._lock:
            cur = self._conn.execute(
                """
                INSERT INTO control_log (
                    ts_epoch, ts_iso, source, action, eoj, epc, edt_hex,
                    ok, esv, readback_hex, error, detail_json
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    time.time(),
                    now_iso(),
                    source,
                    action,
                    eoj,
                    epc,
                    edt_hex,
                    1 if ok else 0,
                    esv,
                    readback_hex,
                    error,
                    detail_json,
                ),
            )
            self._conn.commit()
            return int(cur.lastrowid)

    def add_queue_item(
        self,
        *,
        label: str,
        action: str,
        params: dict[str, Any],
        not_before: str | None = None,
        expires_at: str | None = None,
        conditions: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if action not in QUEUE_ALLOWED_ACTIONS:
            raise ValueError(
                f"Unsupported queue action: {action!r}. Allowed: {sorted(QUEUE_ALLOWED_ACTIONS)}"
            )
        if not isinstance(params, dict):
            raise ValueError("params must be a JSON object")
        cond = conditions or {}
        if not isinstance(cond, dict):
            raise ValueError("conditions must be a JSON object")
        unknown_cond = set(cond.keys()) - QUEUE_ALLOWED_CONDITIONS
        if unknown_cond:
            raise ValueError(
                f"Unsupported queue conditions: {sorted(unknown_cond)}. "
                f"Allowed: {sorted(QUEUE_ALLOWED_CONDITIONS)}"
            )

        nb_epoch = parse_iso_epoch(not_before)
        ex_epoch = parse_iso_epoch(expires_at)
        if nb_epoch is not None and ex_epoch is not None and ex_epoch <= nb_epoch:
            raise ValueError("expires_at must be later than not_before")

        created_at = now_iso()
        with self._lock:
            cur = self._conn.execute(
                """
                INSERT INTO command_queue (
                    label, status, created_at, not_before, not_before_epoch,
                    expires_at, expires_epoch, conditions_json, action, params_json
                )
                VALUES (?, 'pending', ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    label.strip() or action,
                    created_at,
                    not_before,
                    nb_epoch,
                    expires_at,
                    ex_epoch,
                    json.dumps(cond, ensure_ascii=False),
                    action,
                    json.dumps(params, ensure_ascii=False),
                ),
            )
            self._conn.commit()
            return self.get_queue_item(int(cur.lastrowid))  # type: ignore[return-value]

    def _decode_queue_row(self, row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        d["conditions"] = json.loads(d.pop("conditions_json") or "{}")
        d["params"] = json.loads(d.pop("params_json") or "{}")
        d["result"] = json.loads(d.pop("result_json")) if d.get("result_json") else None
        return d

    def get_queue_item(self, item_id: int) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM command_queue WHERE id = ?", (item_id,)
            ).fetchone()
            return self._decode_queue_row(row) if row else None

    def list_queue_items(
        self,
        *,
        status: str | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 500))
        with self._lock:
            if status:
                rows = self._conn.execute(
                    "SELECT * FROM command_queue WHERE status = ? ORDER BY id DESC LIMIT ?",
                    (status, limit),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM command_queue ORDER BY id DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            return [self._decode_queue_row(r) for r in rows]

    def cancel_queue_item(self, item_id: int) -> dict[str, Any] | None:
        with self._lock:
            item = self.get_queue_item(item_id)
            if item is None:
                return None
            if item["status"] != "pending":
                return item
            self._conn.execute(
                "UPDATE command_queue SET status = 'cancelled', executed_at = ? WHERE id = ?",
                (now_iso(), item_id),
            )
            self._conn.commit()
            return self.get_queue_item(item_id)

    def update_queue_status(
        self,
        item_id: int,
        status: str,
        *,
        result: dict[str, Any] | None = None,
        error: str | None = None,
    ) -> None:
        executed_at = now_iso() if status in ("executed", "failed", "expired", "cancelled") else None
        result_json = json.dumps(result, ensure_ascii=False) if result is not None else None
        with self._lock:
            self._conn.execute(
                """
                UPDATE command_queue
                SET status = ?, executed_at = ?, result_json = ?, error = ?
                WHERE id = ?
                """,
                (status, executed_at, result_json, error, item_id),
            )
            self._conn.commit()

    def get_telemetry_series(self, hours: float = 24.0, limit: int = 2000) -> list[dict[str, Any]]:
        cutoff = time.time() - max(0.1, float(hours)) * 3600.0
        limit = max(1, min(int(limit), 10000))
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT * FROM (
                    SELECT * FROM telemetry
                    WHERE ts_epoch >= ?
                    ORDER BY ts_epoch DESC
                    LIMIT ?
                ) sub ORDER BY ts_epoch ASC
                """,
                (cutoff, limit),
            ).fetchall()
            return [dict(r) for r in rows]

    def get_meter_history(self, granularity: str = "hourly", limit: int | None = None) -> list[dict[str, Any]]:
        g = granularity.strip().lower()
        with self._lock:
            if g == "hourly":
                lim = max(1, min(int(limit or 48), 2000))
                rows = self._conn.execute(
                    """
                    SELECT * FROM (
                        SELECT date_str, hour, elec_wh, water_l, gas_l, gas_bath_l, updated_at
                        FROM meter_hourly
                        ORDER BY date_str DESC, hour DESC
                        LIMIT ?
                    ) sub ORDER BY date_str ASC, hour ASC
                    """,
                    (lim,),
                ).fetchall()
            elif g == "daily":
                lim = max(1, min(int(limit or 60), 1000))
                rows = self._conn.execute(
                    """
                    SELECT * FROM (
                        SELECT date_str, elec_wh, water_l, gas_l, gas_bath_l, updated_at
                        FROM meter_daily
                        ORDER BY date_str DESC
                        LIMIT ?
                    ) sub ORDER BY date_str ASC
                    """,
                    (lim,),
                ).fetchall()
            elif g == "monthly":
                lim = max(1, min(int(limit or 24), 240))
                rows = self._conn.execute(
                    """
                    SELECT * FROM (
                        SELECT month_str, elec_wh, water_l, gas_l, gas_bath_l, updated_at
                        FROM meter_monthly
                        ORDER BY month_str DESC
                        LIMIT ?
                    ) sub ORDER BY month_str ASC
                    """,
                    (lim,),
                ).fetchall()
            else:
                raise ValueError(f"Invalid granularity: {granularity!r} (hourly|daily|monthly)")
            return [dict(r) for r in rows]

    def get_today_summary(self, today_str: str | None = None) -> dict[str, Any]:
        today = today_str or now_jst().date().isoformat()
        month = today[:7]
        with self._lock:
            d_row = self._conn.execute(
                "SELECT date_str, elec_wh, water_l, gas_l, gas_bath_l FROM meter_daily WHERE date_str = ?",
                (today,),
            ).fetchone()
            m_row = self._conn.execute(
                "SELECT month_str, elec_wh, water_l, gas_l, gas_bath_l FROM meter_monthly WHERE month_str = ?",
                (month,),
            ).fetchone()
            return {
                "today": dict(d_row) if d_row else {"date_str": today, "elec_wh": None, "water_l": None, "gas_l": None, "gas_bath_l": None},
                "month": dict(m_row) if m_row else {"month_str": month, "elec_wh": None, "water_l": None, "gas_l": None, "gas_bath_l": None},
            }

    def get_events(self, limit: int = 50) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 500))
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM state_events ORDER BY ts_epoch DESC, id DESC LIMIT ?",
                (limit,),
            ).fetchall()
            out: list[dict[str, Any]] = []
            for r in rows:
                d = dict(r)
                d["detail"] = json.loads(d.pop("detail_json")) if d.get("detail_json") else None
                out.append(d)
            return out

    def get_control_logs(self, limit: int = 50) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 500))
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM control_log ORDER BY ts_epoch DESC, id DESC LIMIT ?",
                (limit,),
            ).fetchall()
            out: list[dict[str, Any]] = []
            for r in rows:
                d = dict(r)
                d["ok"] = bool(d["ok"])
                d["detail"] = json.loads(d.pop("detail_json")) if d.get("detail_json") else None
                out.append(d)
            return out

    def get_stats(self) -> dict[str, Any]:
        with self._lock:
            counts: dict[str, int] = {}
            for table in (
                "telemetry",
                "meter_hourly",
                "meter_daily",
                "meter_monthly",
                "state_events",
                "command_queue",
                "control_log",
            ):
                counts[table] = int(
                    self._conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                )
            size_bytes = self.db_path.stat().st_size if self.db_path.exists() else 0
            return {
                "db_path": str(self.db_path),
                "db_size_bytes": size_bytes,
                "row_counts": counts,
                "last_backup_at": self.get_app_state("last_backup_at"),
                "last_backup_path": self.get_app_state("last_backup_path"),
                "last_history_sync_at": self.get_app_state("last_history_sync_at"),
            }

    def export_csv(self, table: str, days: int | None = None) -> str:
        buf = io.StringIO()
        writer = csv.writer(buf)
        with self._lock:
            if table == "telemetry":
                if days is not None:
                    cutoff = time.time() - max(1, int(days)) * 86400.0
                    cur = self._conn.execute(
                        "SELECT * FROM telemetry WHERE ts_epoch >= ? ORDER BY ts_epoch ASC",
                        (cutoff,),
                    )
                else:
                    cur = self._conn.execute("SELECT * FROM telemetry ORDER BY ts_epoch ASC")
            elif table == "hourly":
                cur = self._conn.execute(
                    "SELECT date_str, hour, elec_wh, water_l, gas_l, gas_bath_l, updated_at "
                    "FROM meter_hourly ORDER BY date_str ASC, hour ASC"
                )
            elif table == "daily":
                cur = self._conn.execute(
                    "SELECT date_str, elec_wh, water_l, gas_l, gas_bath_l, updated_at "
                    "FROM meter_daily ORDER BY date_str ASC"
                )
            elif table == "monthly":
                cur = self._conn.execute(
                    "SELECT month_str, elec_wh, water_l, gas_l, gas_bath_l, updated_at "
                    "FROM meter_monthly ORDER BY month_str ASC"
                )
            else:
                raise ValueError(f"Unsupported CSV export table: {table!r}")

            headers = [d[0] for d in cur.description]
            writer.writerow(headers)
            for row in cur.fetchall():
                writer.writerow(list(row))
        return buf.getvalue()

    def backup_database(self, backup_dir: Path, keep_days: int = 90) -> Path:
        backup_dir = Path(backup_dir)
        backup_dir.mkdir(parents=True, exist_ok=True)
        date_str = now_jst().date().isoformat()
        target = backup_dir / f"rinai-{date_str}.db"
        with self._lock:
            dst = sqlite3.connect(str(target))
            try:
                self._conn.backup(dst)
            finally:
                dst.close()
        cutoff = time.time() - max(1, int(keep_days)) * 86400.0
        for p in backup_dir.glob("rinai-*.db"):
            try:
                if p != target and p.stat().st_mtime < cutoff:
                    p.unlink()
            except OSError:
                pass
        self.set_app_state("last_backup_at", now_iso())
        self.set_app_state("last_backup_path", str(target))
        self.set_app_state("last_backup_date", date_str)
        return target
