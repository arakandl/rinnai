"""Unit tests for RinaiDB SQLite storage, history merge, queue, CSV export, and backup."""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from rinai_app.db import RinaiDB


class TestRinaiDB(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "rinai.db"
        self.db = RinaiDB(self.db_path)

    def tearDown(self) -> None:
        self.db.close()
        self.tmp.cleanup()

    def test_telemetry_deltas_and_reset_guard(self) -> None:
        r1 = self.db.insert_telemetry(
            {
                "ts_epoch": 1000.0,
                "ts_iso": "2026-12-29T10:00:00+09:00",
                "electric_cum_wh": 2000,
                "meter_water_l": 1000,
                "meter_gas_m3": 10.500,
                "remaining_water_l": 80,
                "tank_capacity_l": 160,
            }
        )
        self.assertIsNone(r1["delta_elec_wh"])
        r2 = self.db.insert_telemetry(
            {
                "ts_epoch": 1060.0,
                "ts_iso": "2026-12-29T10:01:00+09:00",
                "electric_cum_wh": 2150,
                "meter_water_l": 1020,
                "meter_gas_m3": 10.525,
                "remaining_water_l": 70,
                "tank_capacity_l": 160,
            }
        )
        self.assertEqual(r2["delta_elec_wh"], 150)
        self.assertEqual(r2["delta_water_l"], 20)
        self.assertEqual(r2["delta_gas_l"], 25)
        self.assertEqual(r2["delta_remaining_l"], -10)

        # Simulate counter reset -> cumulative delta should be None (not negative)
        r3 = self.db.insert_telemetry(
            {
                "ts_epoch": 1120.0,
                "ts_iso": "2026-12-29T10:02:00+09:00",
                "electric_cum_wh": 10,
                "meter_water_l": 5,
                "meter_gas_m3": 0.1,
                "remaining_water_l": 65,
            }
        )
        self.assertIsNone(r3["delta_elec_wh"])
        self.assertIsNone(r3["delta_water_l"])
        self.assertIsNone(r3["delta_gas_l"])
        self.assertEqual(r3["delta_remaining_l"], -5)

    def test_meter_history_partial_upsert_preserves_columns(self) -> None:
        self.db.upsert_meter_hourly("elec_wh", [{"date_str": "2026-12-29", "hour": 8, "value": 590}])
        self.db.upsert_meter_hourly("water_l", [{"date_str": "2026-12-29", "hour": 8, "value": 12}])
        self.db.upsert_meter_hourly("gas_l", [{"date_str": "2026-12-29", "hour": 8, "value": 5}])
        rows = self.db.get_meter_history("hourly", limit=10)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["elec_wh"], 590)
        self.assertEqual(rows[0]["water_l"], 12)
        self.assertEqual(rows[0]["gas_l"], 5)

        self.db.upsert_meter_daily("elec_wh", [{"date_str": "2026-12-29", "value": 3090}])
        self.db.upsert_meter_daily("water_l", [{"date_str": "2026-12-29", "value": 341}])
        drows = self.db.get_meter_history("daily", limit=10)
        self.assertEqual(drows[0]["elec_wh"], 3090)
        self.assertEqual(drows[0]["water_l"], 341)

    def test_queue_validation_and_lifecycle(self) -> None:
        with self.assertRaises(ValueError):
            self.db.add_queue_item(label="bad", action="invalid_action", params={})
        with self.assertRaises(ValueError):
            self.db.add_queue_item(
                label="bad cond",
                action="bath_auto",
                params={"enabled": True},
                conditions={"unknown_cond": 1},
            )
        item = self.db.add_queue_item(
            label="留守開始",
            action="away_mode",
            params={"enabled": True},
            not_before="2027-03-10T10:05:00+09:00",
        )
        self.assertEqual(item["status"], "pending")
        cancelled = self.db.cancel_queue_item(item["id"])
        self.assertEqual(cancelled["status"], "cancelled")

    def test_csv_export_and_backup(self) -> None:
        self.db.insert_telemetry({"electric_cum_wh": 100, "remaining_water_l": 90})
        csv_text = self.db.export_csv("telemetry")
        self.assertIn("remaining_water_l", csv_text.splitlines()[0])
        backup_dir = Path(self.tmp.name) / "backups"
        bp = self.db.backup_database(backup_dir, keep_days=30)
        self.assertTrue(bp.is_file())
        self.assertGreater(bp.stat().st_size, 0)


if __name__ == "__main__":
    unittest.main()
