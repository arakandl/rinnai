"""EPC definitions, safe SET whitelist, decoders, and encoders for Rinnai ECO ONE."""

from __future__ import annotations

import calendar
from datetime import date, timedelta
import struct
from typing import Any

from .protocol import (
    EOJ,
    EOJ_ELECTRIC_METER,
    EOJ_GAS_METER,
    EOJ_HYBRID_HEATER,
    EOJ_VENDOR_0F02,
    EOJ_WATER_HEATER,
    EOJ_WATER_METER,
)

# Strict write whitelist: verified standard EPCs on 02A601/027201 plus 0F0201:0xE1
# (01 留守番モード, verified live against the remote control).
# Never allow writes to other 0F0201 EPCs, meter objects, or read-only EPCs (027201:0xD1/0xE1/0xD4/0xEE).
SAFE_SET_WHITELIST: dict[EOJ, set[int]] = {
    EOJ_HYBRID_HEATER: {0xB0, 0xB6, 0xB8, 0xB9},
    EOJ_WATER_HEATER: {0x80, 0x90, 0x91, 0xE3, 0xE4},
    EOJ_VENDOR_0F02: {0xE1},
}

BOIL_AUTO_MAP: dict[int, str] = {
    0x41: "auto",
    0x42: "manual",
    0x43: "stop",
}
BOIL_AUTO_LABELS_JA: dict[str, str] = {
    "auto": "自動沸き上げ",
    "manual": "手動沸き上げ",
    "stop": "手動沸き上げ停止",
}
_BOIL_AUTO_CODE_TO_BYTE = {v: k for k, v in BOIL_AUTO_MAP.items()}

PV_LINKAGE_MAP: dict[int, str] = {
    0x41: "off",
    0x42: "self_consumption",
    0x43: "sell_priority",
    0x44: "economy",
}
PV_LINKAGE_LABELS_JA: dict[str, str] = {
    "off": "モード切",
    "self_consumption": "自家消費",
    "sell_priority": "売電優先",
    "economy": "経済",
}
_PV_LINKAGE_CODE_TO_BYTE = {v: k for k, v in PV_LINKAGE_MAP.items()}

AUX_MODE_MAP: dict[int, str] = {
    0x41: "enabled",
    0x42: "disabled",
}

BATH_STATUS_MAP: dict[int, str] = {
    0x41: "filling",
    0x42: "stopped",
    0x43: "keeping_warm",
}
BATH_STATUS_LABELS_JA: dict[str, str] = {
    "filling": "湯張り中",
    "stopped": "停止中",
    "keeping_warm": "保温中",
}

ELECTRIC_UNIT_MAP: dict[int, float] = {
    0x00: 1.0,
    0x01: 0.1,
    0x02: 0.01,
    0x03: 0.001,
    0x04: 0.0001,
}

WATER_UNIT_MAP: dict[int, float] = {
    0x00: 1.0,
    0x01: 0.1,
    0x02: 0.01,
    0x03: 0.001,
}

EOJ_LABELS_JA: dict[str, str] = {
    "02A601": "ハイブリッド給湯機",
    "027201": "瞬間式給湯器",
    "028001": "電力量メータ",
    "028101": "水流量メータ",
    "028201": "ガスメータ",
    "0F0201": "リンナイ独自クラス (0F0201)",
}

HYBRID_POLL_EPCS = [0x80, 0x85, 0x88, 0xB0, 0xB2, 0xB6, 0xB8, 0xB9, 0xC3, 0xE1, 0xE2]
HEATER_POLL_EPCS = [
    0x80,
    0x88,
    0x89,
    0x90,
    0x91,
    0xD0,
    0xD1,
    0xD4,
    0xD5,
    0xE1,
    0xE2,
    0xE3,
    0xE4,
    0xEE,
    0xEF,
]
ELECTRIC_METER_POLL_EPCS = [0xE0, 0xE2]
WATER_METER_POLL_EPCS = [0xE0, 0xE1]
GAS_METER_POLL_EPCS = [0xE0]
VENDOR_0F02_POLL_EPCS = [0xE1]


def _decode_hhmm(edt: bytes | None) -> str | None:
    if not edt or len(edt) != 2:
        return None
    hh, mm = edt[0], edt[1]
    if hh > 23 or mm > 59:
        return None
    return f"{hh:02d}:{mm:02d}"


def _decode_bool_30_31(edt: bytes | None) -> bool | None:
    if not edt or len(edt) != 1:
        return None
    if edt[0] == 0x30:
        return True
    if edt[0] == 0x31:
        return False
    return None


def _decode_bool_41_42(edt: bytes | None) -> bool | None:
    if not edt or len(edt) != 1:
        return None
    if edt[0] == 0x41:
        return True
    if edt[0] == 0x42:
        return False
    return None


def decode_hybrid_props(props: dict[int, bytes | None]) -> dict[str, Any]:
    """Decode properties read from Hybrid Water Heater (02A601)."""
    raw_85 = props.get(0x85)
    elec_wh = struct.unpack(">I", raw_85)[0] if raw_85 and len(raw_85) == 4 else None

    raw_b0 = props.get(0xB0)
    boil_byte = raw_b0[0] if raw_b0 and len(raw_b0) == 1 else None
    boil_name = BOIL_AUTO_MAP.get(boil_byte) if boil_byte is not None else None

    raw_b8 = props.get(0xB8)
    pv_byte = raw_b8[0] if raw_b8 and len(raw_b8) == 1 else None
    pv_name = PV_LINKAGE_MAP.get(pv_byte) if pv_byte is not None else None

    raw_b9 = props.get(0xB9)
    pv_start = _decode_hhmm(raw_b9[0:2]) if raw_b9 and len(raw_b9) == 4 else None
    pv_end = _decode_hhmm(raw_b9[2:4]) if raw_b9 and len(raw_b9) == 4 else None

    raw_e1 = props.get(0xE1)
    rem_l = struct.unpack(">H", raw_e1)[0] if raw_e1 and len(raw_e1) == 2 else None

    raw_e2 = props.get(0xE2)
    cap_l = struct.unpack(">H", raw_e2)[0] if raw_e2 and len(raw_e2) == 2 else None

    return {
        "hybrid_op_on": _decode_bool_30_31(props.get(0x80)),
        "hybrid_fault": _decode_bool_41_42(props.get(0x88)),
        "electric_cum_wh": elec_wh,
        "electric_cum_kwh": round(elec_wh / 1000.0, 3) if elec_wh is not None else None,
        "boil_auto_code": f"{boil_byte:02X}" if boil_byte is not None else None,
        "boil_auto_setting": boil_name,
        "boil_auto_label": BOIL_AUTO_LABELS_JA.get(boil_name) if boil_name else None,
        "boiling_on": _decode_bool_41_42(props.get(0xB2)),
        "aux_mode_on": _decode_bool_41_42(props.get(0xB6)),
        "pv_mode_code": f"{pv_byte:02X}" if pv_byte is not None else None,
        "pv_linkage_mode": pv_name,
        "pv_linkage_label": PV_LINKAGE_LABELS_JA.get(pv_name) if pv_name else None,
        "pv_start_hhmm": pv_start,
        "pv_end_hhmm": pv_end,
        "supplying_on": _decode_bool_41_42(props.get(0xC3)),
        "remaining_water_l": rem_l,
        "tank_capacity_l": cap_l,
    }


def decode_heater_props(props: dict[int, bytes | None]) -> dict[str, Any]:
    """Decode properties read from Instantaneous Water Heater (027201)."""
    raw_89 = props.get(0x89)
    fault_desc_hex = raw_89.hex().upper() if raw_89 else None

    raw_86 = props.get(0x86)
    maker_fault_hex = raw_86.hex().upper() if raw_86 else None

    raw_d1 = props.get(0xD1)
    hw_temp = raw_d1[0] if raw_d1 and len(raw_d1) == 1 else None

    raw_d4 = props.get(0xD4)
    bath_vol_level = raw_d4[0] if raw_d4 and len(raw_d4) == 1 else None

    raw_d5 = props.get(0xD5)
    bath_vol_max_level = raw_d5[0] if raw_d5 and len(raw_d5) == 1 else None

    raw_e1 = props.get(0xE1)
    bath_temp = raw_e1[0] if raw_e1 and len(raw_e1) == 1 else None

    raw_ee = props.get(0xEE)
    bath_vol_l = struct.unpack(">H", raw_ee)[0] if raw_ee and len(raw_ee) == 2 else None

    raw_ef = props.get(0xEF)
    bath_byte = raw_ef[0] if raw_ef and len(raw_ef) == 1 else None
    bath_status = BATH_STATUS_MAP.get(bath_byte) if bath_byte is not None else None

    return {
        "heater_op_on": _decode_bool_30_31(props.get(0x80)),
        "heater_fault": _decode_bool_41_42(props.get(0x88)),
        "fault_desc_hex": fault_desc_hex,
        "maker_fault_hex": maker_fault_hex,
        "bath_timer_on": _decode_bool_41_42(props.get(0x90)),
        "bath_timer_hhmm": _decode_hhmm(props.get(0x91)),
        "burner_on": _decode_bool_41_42(props.get(0xD0)),
        "hot_water_temp_c": hw_temp,
        "bath_volume_level": bath_vol_level,
        "bath_volume_max_level": bath_vol_max_level,
        "bath_temp_c": bath_temp,
        "bath_burner_on": _decode_bool_41_42(props.get(0xE2)),
        "bath_auto_on": _decode_bool_41_42(props.get(0xE3)),
        "bath_reheat_on": _decode_bool_41_42(props.get(0xE4)),
        "bath_volume_l": bath_vol_l,
        "bath_status_code": f"{bath_byte:02X}" if bath_byte is not None else None,
        "bath_status": bath_status,
        "bath_status_label": BATH_STATUS_LABELS_JA.get(bath_status) if bath_status else None,
    }


def decode_meter_cumulative(eoj: EOJ, props: dict[int, bytes | None]) -> dict[str, Any]:
    """Decode cumulative standard meter values (028001 / 028101 / 028201)."""
    raw_e0 = props.get(0xE0)
    if not raw_e0 or len(raw_e0) != 4:
        return {}
    raw_val = struct.unpack(">I", raw_e0)[0]

    if eoj == EOJ_ELECTRIC_METER:
        raw_unit = props.get(0xE2)
        unit_code = raw_unit[0] if raw_unit and len(raw_unit) == 1 else 0x02
        mult = ELECTRIC_UNIT_MAP.get(unit_code, 0.01)
        kwh = round(raw_val * mult, 4)
        wh = int(round(kwh * 1000.0))
        return {
            "meter_elec_raw": raw_val,
            "meter_elec_unit": mult,
            "meter_elec_kwh": kwh,
            "meter_elec_wh": wh,
        }

    if eoj == EOJ_WATER_METER:
        raw_unit = props.get(0xE1)
        unit_code = raw_unit[0] if raw_unit and len(raw_unit) == 1 else 0x03
        mult = WATER_UNIT_MAP.get(unit_code, 0.001)
        m3 = round(raw_val * mult, 4)
        liters = int(round(m3 * 1000.0))
        return {
            "meter_water_raw": raw_val,
            "meter_water_unit": mult,
            "meter_water_m3": m3,
            "meter_water_l": liters,
        }

    if eoj == EOJ_GAS_METER:
        m3 = round(raw_val * 0.001, 4)
        return {
            "meter_gas_raw": raw_val,
            "meter_gas_m3": m3,
            "meter_gas_l": raw_val,
        }

    return {}


def decode_hourly_history(edt: bytes, scale: float = 1.0) -> list[dict[str, Any]]:
    """Decode Rinnai 99-byte hourly meter history (today + yesterday, 24h each).

    Layout: [YY, MM, DD] + 48 x uint16 BE.
    Indices 0..23: 20YY-MM-DD hours 0..23.
    Indices 24..47: previous calendar day hours 0..23.
    Values >= 0xFFFE denote unmeasured/future slots.
    """
    if len(edt) != 99:
        raise ValueError(f"Expected 99 bytes for hourly history, got {len(edt)}")
    yy, mm, dd = edt[0], edt[1], edt[2]
    today = date(2000 + yy, mm, dd)
    yesterday = today - timedelta(days=1)
    vals = struct.unpack(">48H", edt[3:])

    out: list[dict[str, Any]] = []
    for day_idx, target_day in ((1, yesterday), (0, today)):
        offset = day_idx * 24
        day_str = target_day.isoformat()
        for hour in range(24):
            raw = vals[offset + hour]
            if raw >= 0xFFFE:
                val: int | float | None = None
            else:
                scaled = raw * scale
                val = int(round(scaled)) if float(scale).is_integer() else round(scaled, 4)
            out.append({"date_str": day_str, "hour": hour, "value": val})
    return out


def decode_daily_history(edt: bytes, scale: float = 1.0) -> list[dict[str, Any]]:
    """Decode Rinnai 126-byte daily meter history (this month + previous month, 31d each).

    Layout: [YY, MM] + 62 x uint16 BE.
    Indices 0..30: 20YY-MM days 1..31.
    Indices 31..61: previous month days 1..31.
    Invalid calendar dates (e.g. Nov 31) and values >= 0xFFFE are skipped or set to None.
    """
    if len(edt) != 126:
        raise ValueError(f"Expected 126 bytes for daily history, got {len(edt)}")
    yy, mm = edt[0], edt[1]
    this_year = 2000 + yy
    this_month = mm
    if this_month == 1:
        prev_year, prev_month = this_year - 1, 12
    else:
        prev_year, prev_month = this_year, this_month - 1

    vals = struct.unpack(">62H", edt[2:])
    out: list[dict[str, Any]] = []
    for block_idx, year, month in ((1, prev_year, prev_month), (0, this_year, this_month)):
        offset = block_idx * 31
        days_in_month = calendar.monthrange(year, month)[1]
        for day_num in range(1, days_in_month + 1):
            raw = vals[offset + (day_num - 1)]
            if raw >= 0xFFFE:
                continue
            scaled = raw * scale
            val: int | float = int(round(scaled)) if float(scale).is_integer() else round(scaled, 4)
            out.append({"date_str": f"{year:04d}-{month:02d}-{day_num:02d}", "value": val})
    return out


def decode_monthly_history(edt: bytes, scale: float = 1.0) -> list[dict[str, Any]]:
    """Decode Rinnai 97-byte monthly meter history (this year + previous year, 12m each).

    Layout: [YY] + 24 x uint32 BE.
    Indices 0..11: 20YY-01..12.
    Indices 12..23: 20(YY-1)-01..12.
    """
    if len(edt) != 97:
        raise ValueError(f"Expected 97 bytes for monthly history, got {len(edt)}")
    this_year = 2000 + edt[0]
    prev_year = this_year - 1
    vals = struct.unpack(">24I", edt[1:])

    out: list[dict[str, Any]] = []
    for block_idx, year in ((1, prev_year), (0, this_year)):
        offset = block_idx * 12
        for month_num in range(1, 13):
            raw = vals[offset + (month_num - 1)]
            if raw >= 0xFFFFFFFE:
                val: int | float | None = None
            else:
                scaled = raw * scale
                val = int(round(scaled)) if float(scale).is_integer() else round(scaled, 4)
            out.append({"month_str": f"{year:04d}-{month_num:02d}", "value": val})
    return out


def encode_hhmm(hhmm: str) -> bytes:
    text = hhmm.strip()
    if ":" not in text:
        raise ValueError(f"Expected HH:MM time string, got {hhmm!r}")
    hh_s, mm_s = text.split(":", 1)
    hh, mm = int(hh_s), int(mm_s)
    if not (0 <= hh <= 23 and 0 <= mm <= 59):
        raise ValueError(f"Time out of range: {hhmm!r}")
    return bytes([hh, mm])


def encode_hhmm_range(start_hhmm: str, end_hhmm: str) -> bytes:
    return encode_hhmm(start_hhmm) + encode_hhmm(end_hhmm)


def encode_boil_mode(mode: str) -> bytes:
    key = mode.strip().lower()
    if key in _BOIL_AUTO_CODE_TO_BYTE:
        return bytes([_BOIL_AUTO_CODE_TO_BYTE[key]])
    if key in ("41", "0x41"):
        return b"\x41"
    if key in ("42", "0x42"):
        return b"\x42"
    if key in ("43", "0x43"):
        return b"\x43"
    raise ValueError(f"Invalid boil mode: {mode!r} (expected auto|manual|stop)")


def encode_pv_mode(mode: str) -> bytes:
    key = mode.strip().lower()
    if key in _PV_LINKAGE_CODE_TO_BYTE:
        return bytes([_PV_LINKAGE_CODE_TO_BYTE[key]])
    if key in ("41", "0x41"):
        return b"\x41"
    if key in ("42", "0x42"):
        return b"\x42"
    if key in ("43", "0x43"):
        return b"\x43"
    if key in ("44", "0x44"):
        return b"\x44"
    raise ValueError(
        f"Invalid pv linkage mode: {mode!r} (expected off|self_consumption|sell_priority|economy)"
    )


def encode_on_off_41_42(enabled: bool) -> bytes:
    return b"\x41" if enabled else b"\x42"


def decode_vendor_0f02_props(props: dict[int, bytes | None]) -> dict[str, Any]:
    """Decode verified Rinnai vendor 0F0201 properties (0xE1 = 留守番モード)."""
    raw_e1 = props.get(0xE1)
    rusuban_on: bool | None = None
    if raw_e1 and len(raw_e1) == 1:
        if raw_e1[0] == 0x31:
            rusuban_on = True
        elif raw_e1[0] == 0x30:
            rusuban_on = False
    return {"rusuban_on": rusuban_on}


def encode_op_status_30_31(enabled: bool) -> bytes:
    return b"\x30" if enabled else b"\x31"


def encode_rusuban_30_31(enabled: bool) -> bytes:
    """Encode 0F0201:0xE1 (01 留守番モード): 0x31 = する (ON), 0x30 = しない (OFF)."""
    return b"\x31" if enabled else b"\x30"
