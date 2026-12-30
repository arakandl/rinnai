"""Minimal zero-dependency ECHONET Lite frame codec."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Tuple

EOJ = Tuple[int, int, int]

ECHONET_PORT = 3610
EHD1_ECHONET_LITE = 0x10
EHD2_FORMAT_1 = 0x81

CONTROLLER_EOJ: EOJ = (0x05, 0xFF, 0x01)
NODE_PROFILE_EOJ: EOJ = (0x0E, 0xF0, 0x01)

EOJ_WATER_HEATER: EOJ = (0x02, 0x72, 0x01)
EOJ_ELECTRIC_METER: EOJ = (0x02, 0x80, 0x01)
EOJ_WATER_METER: EOJ = (0x02, 0x81, 0x01)
EOJ_GAS_METER: EOJ = (0x02, 0x82, 0x01)
EOJ_HYBRID_HEATER: EOJ = (0x02, 0xA6, 0x01)
EOJ_VENDOR_0F02: EOJ = (0x0F, 0x02, 0x01)

ALL_ECOONE_EOJS: tuple[EOJ, ...] = (
    EOJ_HYBRID_HEATER,
    EOJ_WATER_HEATER,
    EOJ_ELECTRIC_METER,
    EOJ_WATER_METER,
    EOJ_GAS_METER,
    EOJ_VENDOR_0F02,
)

# ESV codes
SETI = 0x60
SETC = 0x61
GET = 0x62
INF_REQ = 0x63
SET_RES = 0x71
GET_RES = 0x72
INF = 0x73
SETI_SNA = 0x50
SETC_SNA = 0x51
GET_SNA = 0x52

_ESV_NAMES = {
    SETI: "SetI",
    SETC: "SetC",
    GET: "Get",
    INF_REQ: "INF_REQ",
    SET_RES: "Set_Res",
    GET_RES: "Get_Res",
    INF: "INF",
    SETI_SNA: "SetI_SNA",
    SETC_SNA: "SetC_SNA",
    GET_SNA: "Get_SNA",
}


@dataclass(frozen=True)
class Property:
    epc: int
    edt: bytes = b""

    @property
    def pdc(self) -> int:
        return len(self.edt)


@dataclass(frozen=True)
class Frame:
    tid: int
    seoj: EOJ
    deoj: EOJ
    esv: int
    properties: list[Property]


def esv_name(esv: int) -> str:
    return _ESV_NAMES.get(esv, f"0x{esv:02X}")


def format_eoj(eoj: EOJ) -> str:
    return f"{eoj[0]:02X}{eoj[1]:02X}{eoj[2]:02X}"


def parse_eoj(text: str) -> EOJ:
    cleaned = text.strip().lower().removeprefix("0x").replace(" ", "").replace(":", "")
    if len(cleaned) != 6:
        raise ValueError(f"Invalid EOJ string: {text!r}")
    raw = bytes.fromhex(cleaned)
    return (raw[0], raw[1], raw[2])


def encode_frame(frame: Frame) -> bytes:
    if not (0 <= frame.tid <= 0xFFFF):
        raise ValueError(f"TID out of range: {frame.tid}")
    if len(frame.properties) > 255:
        raise ValueError(f"Too many properties: {len(frame.properties)}")

    buf = bytearray(12)
    buf[0] = EHD1_ECHONET_LITE
    buf[1] = EHD2_FORMAT_1
    buf[2] = (frame.tid >> 8) & 0xFF
    buf[3] = frame.tid & 0xFF
    buf[4:7] = bytes(frame.seoj)
    buf[7:10] = bytes(frame.deoj)
    buf[10] = frame.esv & 0xFF
    buf[11] = len(frame.properties)

    for prop in frame.properties:
        if len(prop.edt) > 255:
            raise ValueError(f"EDT too long for EPC 0x{prop.epc:02X}: {len(prop.edt)}")
        buf.append(prop.epc & 0xFF)
        buf.append(len(prop.edt))
        buf.extend(prop.edt)

    return bytes(buf)


def decode_frame(data: bytes) -> Frame:
    if len(data) < 12:
        raise ValueError(f"Frame too short: {len(data)} bytes")
    if data[0] != EHD1_ECHONET_LITE or data[1] != EHD2_FORMAT_1:
        raise ValueError(f"Unsupported EHD header: {data[0]:02X}{data[1]:02X}")

    tid = (data[2] << 8) | data[3]
    seoj: EOJ = (data[4], data[5], data[6])
    deoj: EOJ = (data[7], data[8], data[9])
    esv = data[10]
    opc = data[11]

    props: list[Property] = []
    idx = 12
    for _ in range(opc):
        if idx + 2 > len(data):
            raise ValueError("Truncated property header")
        epc = data[idx]
        pdc = data[idx + 1]
        idx += 2
        if idx + pdc > len(data):
            raise ValueError(f"Truncated property data for EPC 0x{epc:02X}")
        edt = data[idx : idx + pdc]
        idx += pdc
        props.append(Property(epc=epc, edt=edt))

    return Frame(tid=tid, seoj=seoj, deoj=deoj, esv=esv, properties=props)


def decode_property_map(edt: bytes) -> list[int]:
    """Decode ECHONET Lite property map (0x9D / 0x9E / 0x9F)."""
    if not edt:
        return []
    count = edt[0]
    if count < 16:
        return sorted(edt[1 : 1 + count])
    if len(edt) < 17:
        raise ValueError(f"Bitmap property map too short: {len(edt)} bytes")
    epcs: list[int] = []
    for byte_idx in range(16):
        mask = edt[1 + byte_idx]
        for bit in range(8):
            if mask & (1 << bit):
                epcs.append(((bit + 8) << 4) | byte_idx)
    return sorted(epcs)
