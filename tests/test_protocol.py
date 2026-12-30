"""Unit tests for ECHONET Lite frame codec, property maps, ECO ONE decoders, and SET whitelist."""

from __future__ import annotations

import unittest

from rinai_el import (
    CONTROLLER_EOJ,
    EOJ_ELECTRIC_METER,
    EOJ_GAS_METER,
    EOJ_HYBRID_HEATER,
    EOJ_VENDOR_0F02,
    EOJ_WATER_HEATER,
    EOJ_WATER_METER,
    GET,
    EchonetClient,
    Frame,
    Property,
    decode_daily_history,
    decode_frame,
    decode_heater_props,
    decode_hourly_history,
    decode_hybrid_props,
    decode_meter_cumulative,
    decode_monthly_history,
    decode_property_map,
    decode_vendor_0f02_props,
    encode_boil_mode,
    encode_frame,
    encode_hhmm,
    encode_hhmm_range,
    encode_pv_mode,
    encode_rusuban_30_31,
)

# Sample captured ECHONET Lite payloads from Rinnai ECO ONE
RAW_0272_SET_MAP = bytes.fromhex("078081909193e3e4")
RAW_0272_GET_MAP = bytes.fromhex("23236341c3602081808181838001834242")
RAW_02A6_GET_MAP = bytes.fromhex("1309414913000108000908010000020202")
RAW_0F02_SET_MAP = bytes.fromhex("1440414042404060202060202020202020")

RAW_0280_F3 = bytes.fromhex(
    "1a0c1d00010001000100010001000100010039003b001d0001000100010001000100010001000100330038002afffefffefffe"
    "000100060006000600060006001700490048001b000100010001000100010001000100010036002d0035001200010001"
)
RAW_0280_F4 = bytes.fromhex(
    "1a0c0112012400fc00f4008000c90137011d014800fc0134012f010a01180154015101220121013301a1026b01a8016e01290173020901f4019b0135fffefffe"
    "00ce00b200e300df00e000c600a900f500d600ef00e900d100dd00df00f400d70107010f010000e600ee011b0112011901100110011c011a0128011cfffe"
)
RAW_0280_F5 = bytes.fromhex(
    "1a0000222f000023f8000020eb00001523000014cd0000101300000adb000007be000009c400000e8b00001c5600002532"
    "00002e6b0000295e000022390000147a000015650000101a00000991000006f2000008b100000f5d000019e400002145"
)


class TestProtocol(unittest.TestCase):
    def test_frame_round_trip(self) -> None:
        orig = Frame(
            tid=0x1234,
            seoj=CONTROLLER_EOJ,
            deoj=EOJ_HYBRID_HEATER,
            esv=GET,
            properties=[Property(epc=0xE1, edt=b""), Property(epc=0xB0, edt=b"\x41")],
        )
        encoded = encode_frame(orig)
        decoded = decode_frame(encoded)
        self.assertEqual(decoded, orig)

    def test_property_maps(self) -> None:
        # < 16 list format
        self.assertEqual(
            decode_property_map(RAW_0272_SET_MAP),
            [0x80, 0x81, 0x90, 0x91, 0x93, 0xE3, 0xE4],
        )
        # >= 16 bitmap format
        m_0272_get = decode_property_map(RAW_0272_GET_MAP)
        self.assertEqual(len(m_0272_get), 35)
        self.assertIn(0xD1, m_0272_get)
        self.assertIn(0xFD, m_0272_get)

        m_02a6_get = decode_property_map(RAW_02A6_GET_MAP)
        self.assertEqual(len(m_02a6_get), 19)
        self.assertIn(0xB0, m_02a6_get)
        self.assertIn(0xE2, m_02a6_get)

        m_0f02_set = decode_property_map(RAW_0F02_SET_MAP)
        self.assertEqual(len(m_0f02_set), 20)
        self.assertIn(0xD6, m_0f02_set)

    def test_decode_hybrid_props_real(self) -> None:
        raw = {
            0x80: b"\x30",
            0x85: bytes.fromhex("0022dd8c"),
            0x88: b"\x42",
            0xB0: b"\x41",
            0xB2: b"\x41",
            0xB6: b"\x42",
            0xB8: b"\x41",
            0xB9: bytes.fromhex("061e1000"),
            0xC3: b"\x41",
            0xE1: bytes.fromhex("0020"),
            0xE2: bytes.fromhex("00a0"),
        }
        d = decode_hybrid_props(raw)
        self.assertTrue(d["hybrid_op_on"])
        self.assertFalse(d["hybrid_fault"])
        self.assertEqual(d["electric_cum_wh"], 2284940)
        self.assertAlmostEqual(d["electric_cum_kwh"], 2284.94, places=3)
        self.assertEqual(d["boil_auto_setting"], "auto")
        self.assertTrue(d["boiling_on"])
        self.assertFalse(d["aux_mode_on"])
        self.assertEqual(d["pv_linkage_mode"], "off")
        self.assertEqual(d["pv_start_hhmm"], "06:30")
        self.assertEqual(d["pv_end_hhmm"], "16:00")
        self.assertTrue(d["supplying_on"])
        self.assertEqual(d["remaining_water_l"], 32)
        self.assertEqual(d["tank_capacity_l"], 160)

    def test_decode_heater_props_real(self) -> None:
        raw = {
            0x80: b"\x30",
            0x88: b"\x42",
            0x89: b"\x00\x00",
            0x90: b"\x42",
            0x91: bytes.fromhex("141e"),
            0xD0: b"\x41",
            0xD1: b"\x28",
            0xD4: b"\x06",
            0xD5: b"\x0c",
            0xE1: b"\x28",
            0xE2: b"\x42",
            0xE3: b"\x41",
            0xE4: b"\x42",
            0xEE: bytes.fromhex("00c8"),
            0xEF: b"\x43",
        }
        d = decode_heater_props(raw)
        self.assertTrue(d["heater_op_on"])
        self.assertFalse(d["heater_fault"])
        self.assertEqual(d["fault_desc_hex"], "0000")
        self.assertFalse(d["bath_timer_on"])
        self.assertEqual(d["bath_timer_hhmm"], "20:30")
        self.assertTrue(d["burner_on"])
        self.assertEqual(d["hot_water_temp_c"], 40)
        self.assertEqual(d["bath_temp_c"], 40)
        self.assertEqual(d["bath_volume_l"], 200)
        self.assertEqual(d["bath_volume_level"], 6)
        self.assertEqual(d["bath_volume_max_level"], 12)
        self.assertTrue(d["bath_auto_on"])
        self.assertFalse(d["bath_reheat_on"])
        self.assertEqual(d["bath_status"], "keeping_warm")

    def test_decode_meters_real(self) -> None:
        e = decode_meter_cumulative(EOJ_ELECTRIC_METER, {0xE0: bytes.fromhex("00037c8e"), 0xE2: b"\x02"})
        self.assertAlmostEqual(e["meter_elec_kwh"], 2284.94, places=3)
        w = decode_meter_cumulative(EOJ_WATER_METER, {0xE0: bytes.fromhex("0006b881"), 0xE1: b"\x03"})
        self.assertAlmostEqual(w["meter_water_m3"], 440.449, places=4)
        self.assertEqual(w["meter_water_l"], 440449)
        g = decode_meter_cumulative(EOJ_GAS_METER, {0xE0: bytes.fromhex("000424d3")})
        self.assertAlmostEqual(g["meter_gas_m3"], 271.571, places=4)

    def test_decode_vendor_histories_real(self) -> None:
        hourly = decode_hourly_history(RAW_0280_F3, scale=10.0)
        today_rows = [r for r in hourly if r["date_str"] == "2026-12-29"]
        self.assertEqual(len(today_rows), 24)
        self.assertEqual(sum(r["value"] for r in today_rows if r["value"] is not None), 3090)
        self.assertIsNone(today_rows[21]["value"])
        self.assertIsNone(today_rows[23]["value"])
        yest_rows = [r for r in hourly if r["date_str"] == "2026-12-28"]
        self.assertEqual(sum(r["value"] for r in yest_rows if r["value"] is not None), 4060)

        daily = decode_daily_history(RAW_0280_F4, scale=10.0)
        dec_rows = [r for r in daily if r["date_str"].startswith("2026-12-")]
        nov_rows = [r for r in daily if r["date_str"].startswith("2026-11-")]
        self.assertEqual(len(dec_rows), 29)  # 30 and 31 are 0xFFFE
        self.assertEqual(len(nov_rows), 30)  # Nov 31 skipped
        self.assertEqual(sum(r["value"] for r in dec_rows), 95220)
        self.assertEqual(sum(r["value"] for r in nov_rows), 72540)

        monthly = decode_monthly_history(RAW_0280_F5, scale=10.0)
        y2026 = [r for r in monthly if r["month_str"].startswith("2026-")]
        y2025 = [r for r in monthly if r["month_str"].startswith("2025-")]
        self.assertEqual(len(y2026), 12)
        self.assertEqual(len(y2025), 12)
        self.assertEqual(sum(r["value"] for r in y2026), 689970)
        self.assertEqual(sum(r["value"] for r in y2025), 716050)

    def test_encoders(self) -> None:
        self.assertEqual(encode_hhmm("20:30"), bytes([20, 30]))
        self.assertEqual(encode_hhmm_range("06:30", "16:00"), bytes([6, 30, 16, 0]))
        self.assertEqual(encode_boil_mode("stop"), b"\x43")
        self.assertEqual(encode_pv_mode("self_consumption"), b"\x42")
        self.assertEqual(encode_rusuban_30_31(True), b"\x31")
        self.assertEqual(encode_rusuban_30_31(False), b"\x30")
        self.assertFalse(decode_vendor_0f02_props({0xE1: b"\x30"})["rusuban_on"])
        self.assertTrue(decode_vendor_0f02_props({0xE1: b"\x31"})["rusuban_on"])
        with self.assertRaises(ValueError):
            encode_hhmm("25:00")

    def test_set_whitelist_blocks_unsafe_writes(self) -> None:
        client = EchonetClient(bind_ip="127.0.0.2", port=0)
        for eoj, epc in (
            (EOJ_VENDOR_0F02, 0xD6),
            (EOJ_VENDOR_0F02, 0xE9),
            (EOJ_WATER_HEATER, 0xD1),  # hot water temp (read-only)
            (EOJ_WATER_HEATER, 0xE1),  # bath temp (read-only)
            (EOJ_WATER_HEATER, 0xEE),  # bath volume (read-only)
            (EOJ_ELECTRIC_METER, 0xF7),
            (EOJ_GAS_METER, 0xFA),
        ):
            with self.assertRaises(PermissionError):
                client.set_property("127.0.0.2", eoj, epc, b"\x41")


if __name__ == "__main__":
    unittest.main()
