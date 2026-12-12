"""Pruebas de integración de la API web con un router falso."""

from __future__ import annotations

import time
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

    def _wait_job(self, job_id: str) -> dict:
        last = None
        for _ in range(300):
            response = self.client.get(f"/api/unblock/jobs/{job_id}")
            self.assertEqual(response.status_code, 200, response.get_json())
            last = response.get_json()["job"]
            if last["status"] != "running":
                return last
            time.sleep(0.01)
        self.fail(f"El trabajo {job_id} no terminó: {last}")

    def tearDown(self):
        self.db.close()

    def test_dashboard_includes_parental_and_mac_sections(self):
        response = self.client.get("/api/dashboard")
        self.assertEqual(response.status_code, 200)
        data = response.get_json()
        self.assertTrue(data["ok"])
        self.assertIn("parental", data)
        self.assertIn("mac_management", data)
        self.assertIn("schedule", data)
        self.assertEqual(data["schedule"]["blocked_count"], 0)
        self.assertEqual(data["mac_management"]["device_key"], "tablet")
        page = self.client.get("/")
        self.assertEqual(page.status_code, 200)
        self.assertIn(b'id="unblockProgress"', page.data)
        self.assertIn(b'id="unblockProgressSteps"', page.data)

    def test_public_schedule_is_available_without_pin(self):
        public = self.client.get("/api/public-status")
        self.assertEqual(public.status_code, 200)
        self.assertIn("schedule", public.get_json())

        config = replace(self.config, dashboard_pin="1234")
        app = create_app(self.service, config)
        client = app.test_client()

        public = client.get("/api/public-status")
        self.assertEqual(public.status_code, 200)
        self.assertTrue(public.get_json()["ok"])

        private = client.get("/api/status")
        self.assertEqual(private.status_code, 401)

        login = client.get("/login")
        self.assertEqual(login.status_code, 200)
        self.assertIn(b'id="publicBlockedList"', login.data)
        self.assertIn(b'id="publicUpcomingList"', login.data)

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

    def test_devices_crud_and_discovery_endpoints(self):
        listed = self.client.get("/api/devices")
        self.assertEqual(listed.status_code, 200)
        self.assertEqual(len(listed.get_json()["devices"]), 2)

        created = self.client.post(
            "/api/devices",
            json={
                "actor": "Ana",
                "name": "Consola de juegos",
                "mac": "AA:BB:CC:DD:EE:10",
            },
        )
        self.assertEqual(created.status_code, 200, created.get_json())
        device = created.get_json()["device"]
        self.assertEqual(device["name"], "Consola de juegos")
        self.assertEqual(device["key"], "consola-de-juegos")

        duplicate = self.client.post(
            "/api/devices",
            json={"actor": "Ana", "name": "Otra", "mac": "AA:BB:CC:DD:EE:10"},
        )
        self.assertEqual(duplicate.status_code, 400)

        renamed = self.client.put(
            f"/api/devices/{device['key']}",
            json={"actor": "Ana", "name": "Consola principal"},
        )
        self.assertEqual(renamed.status_code, 200)
        self.assertEqual(renamed.get_json()["device"]["name"], "Consola principal")

        self.router.network_devices = [
            NetworkDevice("Consola principal", "192.168.1.70", "AA:BB:CC:DD:EE:10"),
            NetworkDevice("iPad de Ana", "192.168.1.50", "AA:BB:CC:DD:EE:11"),
        ]
        discovered = self.client.get("/api/devices/discover")
        self.assertEqual(discovered.status_code, 200)
        data = discovered.get_json()
        item = next(
            item for item in data["devices"] if item["mac"] == "AA:BB:CC:DD:EE:10"
        )
        self.assertTrue(item["already_added"])
        self.assertEqual(item["device_key"], device["key"])

        deleted = self.client.delete(
            f"/api/devices/{device['key']}", json={"actor": "Ana"}
        )
        self.assertEqual(deleted.status_code, 200, deleted.get_json())
        self.assertNotIn(
            device["key"], self.service.config.devices
        )

    def test_settings_endpoints(self):
        loaded = self.client.get("/api/settings")
        self.assertEqual(loaded.status_code, 200)
        payload = loaded.get_json()["settings"]
        self.assertIn("check_interval_minutes", payload["values"])
        self.assertEqual(payload["readonly"]["web_port"], 8080)

        updated = self.client.put(
            "/api/settings",
            json={
                "actor": "Ana",
                "values": {
                    "check_interval_minutes": 7,
                    "automation_dry_run": True,
                },
            },
        )
        self.assertEqual(updated.status_code, 200, updated.get_json())
        result = updated.get_json()
        self.assertIn("check_interval_minutes", result["changed"])
        self.assertEqual(result["settings"]["values"]["check_interval_minutes"], 7)
        self.assertTrue(result["settings"]["values"]["automation_dry_run"])
        self.assertEqual(self.service.config.check_interval_minutes, 7)

        invalid = self.client.put(
            "/api/settings",
            json={"actor": "Ana", "values": {"web_port": 9999}},
        )
        self.assertEqual(invalid.status_code, 400)

        reset = self.client.delete("/api/settings", json={"actor": "Ana"})
        self.assertEqual(reset.status_code, 200, reset.get_json())
        self.assertEqual(
            reset.get_json()["settings"]["values"]["check_interval_minutes"],
            self.config.check_interval_minutes,
        )
        self.assertEqual(
            self.service.config.check_interval_minutes,
            self.config.check_interval_minutes,
        )

    def test_multi_device_block_and_unblock_endpoints(self):
        actor = ActorContext(name="Ana", source="dashboard")
        added = self.service.add_device(
            actor, name="Consola", mac="AA:BB:CC:DD:EE:10", now=self.t0
        )
        blocked = self.client.post(
            "/api/block-now",
            json={
                "actor": "Ana",
                "device_keys": ["tablet", added["key"]],
                "duration_mode": "minutes",
                "minutes": 15,
            },
        )
        self.assertEqual(blocked.status_code, 200, blocked.get_json())
        result = blocked.get_json()
        self.assertEqual(len(result["block_ids"]), 2)
        self.assertIn("AA:BB:CC:DD:EE:10", self.router.mac_auth_entries)

        unblocked = self.client.post(
            "/api/unblock",
            json={
                "actor": "Ana",
                "device_keys": ["tablet"],
                "duration_mode": "minutes",
                "minutes": 10,
            },
        )
        self.assertEqual(unblocked.status_code, 200, unblocked.get_json())
        self.assertEqual(len(unblocked.get_json()["block_ids"]), 1)
        self.assertNotIn(self.service.config.devices["tablet"].mac_normalized, self.router.mac_auth_entries)
        self.assertIn("AA:BB:CC:DD:EE:10", self.router.mac_auth_entries)

    def test_async_unblock_reports_progress_and_verifies_both_bands(self):
        blocked = self.client.post(
            "/api/block-now",
            json={
                "actor": "Ana",
                "device_keys": ["tablet"],
                "duration_mode": "minutes",
                "minutes": 15,
            },
        )
        self.assertEqual(blocked.status_code, 200, blocked.get_json())

        started = self.client.post(
            "/api/unblock",
            json={
                "actor": "Ana",
                "device_keys": ["tablet"],
                "duration_mode": "minutes",
                "minutes": 10,
                "async": True,
            },
        )
        self.assertEqual(started.status_code, 202, started.get_json())
        job = started.get_json()["job"]
        self.assertEqual(job["status"], "running")

        final = self._wait_job(job["job_id"])
        self.assertEqual(final["status"], "success", final)
        self.assertEqual(final["percent"], 100)
        self.assertEqual(final["bands"]["2.4G"], "verified")
        self.assertEqual(final["bands"]["5G"], "verified")
        self.assertEqual(final["bands"]["auditoria"], "verified")
        self.assertTrue(final["result"]["verified"])
        self.assertEqual(final["result"]["bands_verified"], ["2.4G", "5G"])
        self.assertNotIn(
            self.service.config.devices["tablet"].mac_normalized,
            self.router.mac_auth_entries,
        )
        self.assertTrue(
            any("2.4 GHz" in step["message"] for step in final["steps"])
        )
        self.assertTrue(
            any("5 GHz" in step["message"] for step in final["steps"])
        )

    def test_async_unblock_failure_keeps_block_and_returns_error(self):
        blocked = self.client.post(
            "/api/block-now",
            json={
                "actor": "Ana",
                "device_keys": ["tablet"],
                "duration_mode": "minutes",
                "minutes": 15,
            },
        )
        self.assertEqual(blocked.status_code, 200, blocked.get_json())
        self.router.fail_remove = True

        started = self.client.post(
            "/api/unblock",
            json={
                "actor": "Ana",
                "device_keys": ["tablet"],
                "duration_mode": "minutes",
                "minutes": 10,
                "async": True,
            },
        )
        self.assertEqual(started.status_code, 202, started.get_json())
        final = self._wait_job(started.get_json()["job"]["job_id"])

        self.assertEqual(final["status"], "error", final)
        self.assertEqual(final["bands"]["auditoria"], "error")
        self.assertIn("No se pudo levantar el bloqueo", final["error"])
        self.assertIsNotNone(self.db.get_active_block())
        self.assertIsNone(self.db.get_active_suppression(self.t0))
        event = self.db.recent_events()[0]
        self.assertEqual(event["event_type"], "unblock_error")

    def test_parental_multi_device_endpoint(self):
        response = self.client.post(
            "/api/parental/rules",
            json={
                "actor": "Ana",
                "device_keys": ["projector", "tablet"],
                "name": "Noche",
                "days": [0, 1, 2, 3, 4, 5, 6],
                "start_minute": 0,
                "end_minute": 1440,
            },
        )
        self.assertEqual(response.status_code, 200, response.get_json())
        data = response.get_json()
        self.assertEqual(data["count"], 2)
        self.assertEqual(len(data["rules"]), 2)
        self.assertEqual(
            {rule["device_key"] for rule in data["rules"]},
            {"projector", "tablet"},
        )

    def test_parental_group_endpoints(self):
        created = self.client.post(
            "/api/parental/rules",
            json={
                "actor": "Ana",
                "device_keys": ["projector", "tablet"],
                "name": "Noche",
                "days": [0, 1, 2, 3, 4, 5, 6],
                "start_minute": 0,
                "end_minute": 1440,
            },
        )
        self.assertEqual(created.status_code, 200, created.get_json())
        group_key = created.get_json()["rules"][0]["group_key"]
        dashboard = self.client.get("/api/dashboard").get_json()["parental"]
        self.assertEqual(dashboard["stats"]["groups_count"], 1)
        self.assertEqual(dashboard["groups"][0]["device_count"], 2)

        skipped = self.client.post(
            f"/api/parental/groups/{group_key}/skip",
            json={"actor": "Ana", "skip": True},
        )
        self.assertEqual(skipped.status_code, 200, skipped.get_json())
        self.assertEqual(skipped.get_json()["count"], 2)

        updated = self.client.put(
            f"/api/parental/groups/{group_key}",
            json={
                "actor": "Ana",
                "name": "Noche actualizada",
                "days": [6],
                "start_minute": 21 * 60,
                "end_minute": 23 * 60,
                "enabled": True,
            },
        )
        self.assertEqual(updated.status_code, 200, updated.get_json())
        self.assertEqual(updated.get_json()["count"], 2)
        self.assertEqual(
            {rule["name"] for rule in updated.get_json()["rules"]},
            {"Noche actualizada"},
        )

        deleted = self.client.delete(
            f"/api/parental/groups/{group_key}", json={"actor": "Ana"}
        )
        self.assertEqual(deleted.status_code, 200, deleted.get_json())
        self.assertEqual(deleted.get_json()["count"], 2)
        self.assertEqual(
            self.client.get("/api/dashboard").get_json()["parental"]["rules"], []
        )

    def test_parental_group_update_changes_device_membership(self):
        created = self.client.post(
            "/api/parental/rules",
            json={
                "actor": "Ana",
                "device_keys": ["projector"],
                "name": "Noche",
                "days": [0, 1, 2, 3, 4, 5, 6],
                "start_minute": 0,
                "end_minute": 1440,
            },
        )
        self.assertEqual(created.status_code, 200, created.get_json())
        group_key = created.get_json()["rules"][0]["group_key"]

        updated = self.client.put(
            f"/api/parental/groups/{group_key}",
            json={
                "actor": "Ana",
                "name": "Noche",
                "days": [0, 1, 2, 3, 4, 5, 6],
                "start_minute": 0,
                "end_minute": 1440,
                "enabled": True,
                "device_keys": ["projector", "tablet"],
            },
        )
        self.assertEqual(updated.status_code, 200, updated.get_json())
        self.assertEqual(updated.get_json()["count"], 2)
        self.assertEqual(
            {rule["device_key"] for rule in updated.get_json()["rules"]},
            {"projector", "tablet"},
        )
        dashboard = self.client.get("/api/dashboard").get_json()["parental"]
        self.assertEqual(dashboard["groups"][0]["device_count"], 2)

        rejected = self.client.put(
            f"/api/parental/groups/{group_key}",
            json={
                "actor": "Ana",
                "name": "Noche cambiada",
                "days": [0, 1, 2, 3, 4, 5, 6],
                "start_minute": 0,
                "end_minute": 1440,
                "enabled": True,
                "device_keys": ["projector", "no-existe"],
            },
        )
        self.assertEqual(rejected.status_code, 400, rejected.get_json())
        dashboard = self.client.get("/api/dashboard").get_json()["parental"]
        self.assertEqual(dashboard["groups"][0]["device_count"], 2)
        self.assertEqual(dashboard["groups"][0]["name"], "Noche")


if __name__ == "__main__":
    unittest.main()
