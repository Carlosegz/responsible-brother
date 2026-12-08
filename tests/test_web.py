"""Pruebas de integración de la API web con un router falso."""

from __future__ import annotations

import unittest
from dataclasses import replace
from datetime import datetime, timedelta, timezone

from app.actors import ActorContext
from app.config import load_app_config
from app.db import Database
from app.router import ClientInfo, NetworkDevice
from app.service import AutomationService
from app.web import create_app
from tests.test_service import FakeRouter, both_devices


class WebApiTests(unittest.TestCase):
    def setUp(self):
        self.config = replace(
            load_app_config(),
            db_path=self._db_path(),
            dashboard_pin="",
            block_duration_hours=2.0,
            automation_enabled=False,
        )
        self.db = Database(":memory:")
        self.db.init_schema()
        self.router = FakeRouter()
        self.router.clients = both_devices()
        self.service = AutomationService(self.config, self.db, self.router)
        self.app = create_app(self.service, self.config)
        self.client = self.app.test_client()
        self.t0 = datetime(2026, 12, 6, 20, 0, tzinfo=timezone.utc)

    @staticmethod
    def _db_path():
        from pathlib import Path

        return Path("data/test-web.db")

    def tearDown(self):
        self.db.close()

    def test_dashboard_includes_parental_and_mac_sections(self):
        response = self.client.get("/api/dashboard")
        self.assertEqual(response.status_code, 200)
        data = response.get_json()
        self.assertTrue(data["ok"])
        self.assertIn("parental", data)
        self.assertIn("mac_management", data)
        self.assertEqual(data["mac_management"]["device_key"], "tablet")

    def test_parental_rule_create_skip_and_delete(self):
        payload = {
            "actor": "Ana",
            "device_key": "tablet",
            "name": "Todo el día",
            "days": [0, 1, 2, 3, 4, 5, 6],
            "start_minute": 0,
            "end_minute": 1440,
        }
        created = self.client.post("/api/parental/rules", json=payload)
        self.assertEqual(created.status_code, 200, created.get_json())
        rule = created.get_json()["rule"]
        self.assertTrue(rule["active_now"])

        skipped = self.client.post(
            f"/api/parental/rules/{rule['id']}/skip",
            json={"actor": "Ana", "skip": True},
        )
        self.assertEqual(skipped.status_code, 200)
        self.assertTrue(skipped.get_json()["rule"]["skipped_today"])

        deleted = self.client.delete(
            f"/api/parental/rules/{rule['id']}", json={"actor": "Ana"}
        )
        self.assertEqual(deleted.status_code, 200)
        self.assertTrue(deleted.get_json()["ok"])

    def test_edit_active_block_endpoint(self):
        actor = ActorContext(name="Ana", source="dashboard")
        now = self.service.now_utc()
        block = self.service.manual_block(actor, now=now, duration_minutes=120)
        response = self.client.post(
            f"/api/block/{block['block_id']}/edit",
            json={"actor": "Ana", "mode": "minutes", "minutes": 10},
        )
        self.assertEqual(response.status_code, 200, response.get_json())
        active = self.db.get_block(block["block_id"])
        self.assertIsNotNone(active)
        planned = datetime.fromisoformat(active["planned_end_at"])
        delta = (planned - now).total_seconds() / 60
        self.assertGreaterEqual(delta, 9)
        self.assertLessEqual(delta, 11)

        ended = self.client.post(
            f"/api/block/{block['block_id']}/edit",
            json={"actor": "Ana", "mode": "now"},
        )
        self.assertEqual(ended.status_code, 200)
        self.assertIsNone(self.db.get_active_block())

    def test_mac_candidates_and_update_endpoint(self):
        self.router.clients = [
            ClientInfo("34:5E:08:51:DA:82", "192.168.1.15", "5G", True)
        ]
        self.router.network_devices = [
            NetworkDevice("iPad de Ana", "192.168.1.50", "AA:BB:CC:DD:EE:01")
        ]
        found = self.client.get("/api/devices/tablet/mac-candidates")
        self.assertEqual(found.status_code, 200)
        data = found.get_json()
        self.assertFalse(data["connected"])
        self.assertEqual(data["candidates"][0]["mac"], "AA:BB:CC:DD:EE:01")

        updated = self.client.post(
            "/api/devices/tablet/mac",
            json={
                "actor": "Ana",
                "mac": "AA:BB:CC:DD:EE:01",
                "detected_name": "iPad de Ana",
            },
        )
        self.assertEqual(updated.status_code, 200, updated.get_json())
        self.assertEqual(
            self.service.config.devices["tablet"].mac_normalized,
            "AA:BB:CC:DD:EE:01",
        )
        dashboard = self.client.get("/api/dashboard").get_json()
        self.assertEqual(
            dashboard["mac_management"]["stats"]["total_changes"], 1
        )


if __name__ == "__main__":
    unittest.main()
