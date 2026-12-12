"""Pruebas unitarias de la lógica de automatización con un router falso."""

from __future__ import annotations

import sqlite3
import tempfile
import unittest
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app.actors import ActorContext
from app.config import load_app_config
from app.db import Database
from app.router import ClientInfo, NetworkDevice, RouterError
from app.service import AutomationService
from app.utils import normalize_mac
from tests.test_mac_auth import PerBandFakeRouter


_CONFIG = load_app_config()
PROJECTOR = _CONFIG.devices["projector"].mac_normalized
TABLET = _CONFIG.devices["tablet"].mac_normalized


class FakeRouter:
    def __init__(self):
        self.clients: list[ClientInfo] = []
        self.mac_auth_mode = 0
        self.mac_auth_entries: set[str] = set()
        self.network_devices: list[NetworkDevice] = []
        self.fail_get = False
        self.fail_add = False
        self.fail_remove = False

    def get_clients(self) -> list[ClientInfo]:
        if self.fail_get:
            raise RouterError("router caído")
        return list(self.clients)

    def get_network_devices(self) -> list[NetworkDevice]:
        return list(self.network_devices)

    def prepare_mac_auth_block(
        self, mac: str, ssid_index: int = 0, *, band: str = "5G"
    ) -> dict:
        if self.fail_add:
            raise RouterError("no se pudo agregar")
        normalized = normalize_mac(mac)
        previous_mode = self.mac_auth_mode
        if previous_mode == 2:
            raise RouterError("modo Allow")
        changed_mode = False
        if previous_mode == 0:
            self.mac_auth_mode = 1
            changed_mode = True
        added = normalized not in self.mac_auth_entries
        self.mac_auth_entries.add(normalized)
        return {
            "mechanism": "mac_auth",
            "mac": normalized,
            "ssid_index": ssid_index,
            "band": band,
            "previous_mode": previous_mode,
            "changed_mode": changed_mode,
            "added": added,
        }

    def release_mac_auth_block(self, mac: str, state: dict | None = None) -> bool:
        if self.fail_remove:
            raise RouterError("no se pudo eliminar")
        normalized = normalize_mac(mac)
        state = state or {}
        removed = normalized in self.mac_auth_entries
        self.mac_auth_entries.discard(normalized)
        if state.get("changed_mode", int(state.get("previous_mode", 0)) == 0):
            self.mac_auth_mode = int(state.get("previous_mode", 0))
        return removed

    def release_mac_auth_blocks(
        self,
        macs: list[str],
        state: dict | None = None,
        *,
        restore_mode: bool = True,
    ) -> list[str]:
        removed: list[str] = []
        for mac in macs:
            if self.release_mac_auth_block(mac, state):
                removed.append(normalize_mac(mac))
        return removed

    def get_mac_auth_entries(
        self,
        mode: int | None = None,
        ssid_index: int = 0,
        *,
        band: str = "5G",
    ) -> list[str]:
        effective = self.mac_auth_mode if mode is None else int(mode)
        if effective != 1:
            return []
        return sorted(self.mac_auth_entries)

    def set_mac_auth_mode(
        self, mode: int, ssid_index: int = 0, *, band: str = "5G"
    ) -> None:
        if mode not in {0, 1, 2}:
            raise ValueError("modo inválido")
        self.mac_auth_mode = mode

    def get_mac_auth_snapshot(
        self, ssid_index: int = 0, *, band: str = "5G"
    ) -> dict:
        return {
            "ssid_index": ssid_index,
            "band": band,
            "mode": self.mac_auth_mode,
            "deny_entries": sorted(self.mac_auth_entries),
            "allow_entries": [],
        }


def both_devices():
    return [
        ClientInfo(PROJECTOR, "192.168.1.27", "5G", True),
        ClientInfo(TABLET, "192.168.1.24", "5G", True),
    ]


class AutomationServiceTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tempdir.name) / "test.db"
        self.config = replace(
            load_app_config(),
            db_path=self.db_path,
            automation_dry_run=False,
            automation_enabled=True,
            block_duration_hours=2.0,
        )
        self.db = Database(":memory:")
        self.db.init_schema()
        self.router = FakeRouter()
        self.router.clients = both_devices()
        self.service = AutomationService(self.config, self.db, self.router)
        self.t0 = datetime(2026, 12, 6, 20, 0, tzinfo=timezone.utc)

    def tearDown(self):
        self.db.close()
        self.tempdir.cleanup()

    def test_blocks_when_both_connected(self):
        result = self.service.check_cycle(now=self.t0)
        self.assertEqual(result["action"], "blocked")
        self.assertEqual(self.router.mac_auth_mode, 1)
        self.assertIn(PROJECTOR, self.router.mac_auth_entries)
        active = self.db.get_active_block()
        self.assertIsNotNone(active)
        self.assertEqual(active["mac"], PROJECTOR)
        planned = datetime.fromisoformat(active["planned_end_at"])
        self.assertEqual(planned, self.t0 + timedelta(hours=2))
        events = self.db.recent_events()
        self.assertEqual(events[0]["event_type"], "block")
        self.assertEqual(events[0]["trigger"], "auto")

    def test_no_duplicate_block_while_active(self):
        self.service.check_cycle(now=self.t0)
        result = self.service.check_cycle(now=self.t0 + timedelta(minutes=30))
        self.assertEqual(result["action"], "active_block")
        self.assertEqual(len(self.router.mac_auth_entries), 1)
        blocks = self.db.recent_blocks()
        self.assertEqual(len(blocks), 1)

    def test_auto_block_is_lifted_when_monitored_tablet_disconnects(self):
        self.service.check_cycle(now=self.t0)
        block = self.db.get_active_block()
        self.assertIsNotNone(block)
        self.router.clients = [ClientInfo(PROJECTOR, "192.168.1.27", "5G", True)]

        result = self.service.check_cycle(now=self.t0 + timedelta(minutes=5))

        self.assertEqual(result["action"], "unblocked_monitored_disconnect")
        self.assertIsNone(self.db.get_active_block())
        self.assertNotIn(PROJECTOR, self.router.mac_auth_entries)
        self.assertEqual(self.router.mac_auth_mode, 0)
        ended = self.db.get_block(block["id"])
        self.assertEqual(ended["end_reason"], "auto_monitored_disconnect")
        self.assertTrue(self.db.get_state("autoblock_cooldown_until"))
        events = self.db.recent_events()
        self.assertEqual(events[0]["event_type"], "unblock")
        self.assertEqual(events[0]["trigger"], "auto_monitored_disconnect")
        self.assertIn("Tablet", events[0]["message"])

    def test_manual_block_survives_monitored_tablet_disconnect(self):
        actor = ActorContext(name="Carlos", source="script")
        block = self.service.manual_block(
            actor, duration_minutes=60, now=self.t0
        )
        self.router.clients = [ClientInfo(PROJECTOR, "192.168.1.27", "5G", True)]

        result = self.service.check_cycle(now=self.t0 + timedelta(minutes=5))

        self.assertEqual(result["action"], "active_block")
        self.assertIsNotNone(self.db.get_active_block())
        self.assertIsNone(self.db.get_block(block["block_id"])["ended_at"])
        self.assertIn(PROJECTOR, self.router.mac_auth_entries)
        self.assertEqual(self.router.mac_auth_mode, 1)

    def test_auto_unblock_keeps_other_manual_blocks(self):
        actor = ActorContext(name="Carlos", source="script")
        added = self.service.add_device(
            actor, name="Consola", mac="AA:BB:CC:DD:EE:10", now=self.t0
        )
        console_mac = "AA:BB:CC:DD:EE:10"
        self.service.manual_block(
            actor,
            duration_minutes=60,
            device_keys=[added["key"]],
            now=self.t0,
        )
        self.service.check_cycle(now=self.t0 + timedelta(minutes=1))
        self.router.clients = [ClientInfo(PROJECTOR, "192.168.1.27", "5G", True)]

        result = self.service.check_cycle(now=self.t0 + timedelta(minutes=5))

        self.assertEqual(result["action"], "unblocked_monitored_disconnect")
        active = self.db.get_active_blocks()
        self.assertEqual(len(active), 1)
        self.assertEqual(active[0]["mac"], console_mac)
        self.assertNotIn(PROJECTOR, self.router.mac_auth_entries)
        self.assertIn(console_mac, self.router.mac_auth_entries)
        self.assertEqual(self.router.mac_auth_mode, 1)

    def test_auto_unblock_failure_keeps_block_active(self):
        self.service.check_cycle(now=self.t0)
        self.router.clients = [ClientInfo(PROJECTOR, "192.168.1.27", "5G", True)]
        self.router.fail_remove = True

        result = self.service.check_cycle(now=self.t0 + timedelta(minutes=5))

        self.assertEqual(result["action"], "error")
        self.assertIsNotNone(self.db.get_active_block())
        self.assertIn(PROJECTOR, self.router.mac_auth_entries)
        self.assertEqual(self.router.mac_auth_mode, 1)
        event = self.db.recent_events()[0]
        self.assertEqual(event["event_type"], "unblock_error")
        self.assertEqual(event["trigger"], "auto_monitored_disconnect")

    def test_dry_run_reports_auto_unblock_without_changes(self):
        self.service.check_cycle(now=self.t0)
        self.router.clients = [ClientInfo(PROJECTOR, "192.168.1.27", "5G", True)]

        result = self.service.check_cycle(
            now=self.t0 + timedelta(minutes=5), dry_run=True
        )

        self.assertEqual(result["action"], "dry_run_unblock")
        self.assertIsNotNone(self.db.get_active_block())
        self.assertIn(PROJECTOR, self.router.mac_auth_entries)
        self.assertEqual(self.router.mac_auth_mode, 1)
        self.assertEqual(self.db.recent_events()[0]["event_type"], "block")

    def test_auto_unblock_respects_active_parental_rule(self):
        actor = ActorContext(name="Marta", source="dashboard")
        self.service.create_parental_rule(
            actor,
            device_key="projector",
            name="Tarde",
            days=[6],
            start_minute=14 * 60,
            end_minute=20 * 60,
            now=self.t0,
        )
        self.service.check_cycle(now=self.t0)
        self.router.clients = [ClientInfo(PROJECTOR, "192.168.1.27", "5G", True)]

        result = self.service.check_cycle(now=self.t0 + timedelta(minutes=5))

        self.assertEqual(result["action"], "unblocked_monitored_disconnect")
        self.assertIn("regla parental", result["message"])
        self.assertIsNone(self.db.get_active_block())
        self.assertIn(PROJECTOR, self.router.mac_auth_entries)
        self.assertEqual(self.router.mac_auth_mode, 1)
        events = self.db.recent_events()
        self.assertEqual(events[0]["event_type"], "unblock_denied")
        self.assertEqual(events[0]["trigger"], "parental_rule")
        self.assertEqual(events[1]["event_type"], "unblock")
        self.assertEqual(events[1]["trigger"], "auto_monitored_disconnect")

    def test_expires_after_two_hours_and_does_not_reblock_same_cycle(self):
        self.service.check_cycle(now=self.t0)
        expired = self.service.process_expirations(now=self.t0 + timedelta(hours=2))
        self.assertTrue(expired)
        self.assertEqual(self.router.mac_auth_mode, 0)
        self.assertNotIn(PROJECTOR, self.router.mac_auth_entries)
        self.assertIsNone(self.db.get_active_block())

        result = self.service.check_cycle(now=self.t0 + timedelta(hours=2))
        self.assertEqual(result["action"], "just_unblocked")
        self.assertNotIn(PROJECTOR, self.router.mac_auth_entries)

        result = self.service.check_cycle(now=self.t0 + timedelta(hours=2, minutes=30))
        self.assertEqual(result["action"], "blocked")
        self.assertEqual(self.router.mac_auth_mode, 1)
        self.assertIn(PROJECTOR, self.router.mac_auth_entries)

    def test_does_not_block_with_only_one_device(self):
        self.router.clients = [ClientInfo(PROJECTOR, "192.168.1.27", "5G", True)]
        result = self.service.check_cycle(now=self.t0)
        self.assertEqual(result["action"], "not_both_connected")
        self.assertEqual(self.router.mac_auth_mode, 0)
        self.assertNotIn(PROJECTOR, self.router.mac_auth_entries)
        self.assertIsNone(self.db.get_active_block())

    def test_manual_unblock_suppresses_for_rest_of_local_day(self):
        self.service.check_cycle(now=self.t0)
        actor = ActorContext(
            name="Ana",
            ip="192.168.1.50",
            mac="AA:BB:CC:DD:EE:FF",
            source="script",
        )
        result = self.service.unblock_for_day(
            actor, reason="Prueba", now=self.t0 + timedelta(minutes=30)
        )
        self.assertTrue(result["ok"])
        self.assertEqual(self.router.mac_auth_mode, 0)
        self.assertNotIn(PROJECTOR, self.router.mac_auth_entries)
        self.assertIsNone(self.db.get_active_block())
        suppression = self.db.get_active_suppression(self.t0 + timedelta(minutes=31))
        self.assertIsNotNone(suppression)
        self.assertEqual(suppression["actor_name"], "Ana")

        blocked = self.service.check_cycle(now=self.t0 + timedelta(hours=1))
        self.assertEqual(blocked["action"], "suppressed")
        self.assertNotIn(PROJECTOR, self.router.mac_auth_entries)

        # Al día siguiente, la supresión ya expiró y ambos siguen conectados.
        next_day = self.t0 + timedelta(days=1)
        blocked = self.service.check_cycle(now=next_day)
        self.assertEqual(blocked["action"], "blocked")
        self.assertIn(PROJECTOR, self.router.mac_auth_entries)

    def test_manual_unblock_clears_both_band_entries(self):
        router = PerBandFakeRouter()
        service = AutomationService(self.config, self.db, router)
        actor = ActorContext(name="Ana", source="dashboard")

        service.manual_block(
            actor,
            device_keys=["tablet"],
            duration_minutes=30,
            now=self.t0,
        )
        tablet = self.config.devices["tablet"].mac_normalized
        self.assertEqual(router.entries["2.4G"], {tablet})
        self.assertEqual(router.entries["5G"], {tablet})

        result = service.unblock_for_day(
            actor,
            device_keys=["tablet"],
            now=self.t0 + timedelta(minutes=5),
        )

        self.assertTrue(result["verified"])
        self.assertEqual(router.entries, {"2.4G": set(), "5G": set()})
        self.assertEqual(router.modes, {"2.4G": 0, "5G": 0})
        self.assertIsNone(self.db.get_active_block())

    def test_manual_skip_without_active_block_creates_event_and_suppression(self):
        actor = ActorContext(name="Luis", ip="192.168.1.60", source="script")
        result = self.service.unblock_for_day(actor, now=self.t0)
        self.assertEqual(result["event_type"], "manual_skip")
        self.assertIsNone(self.db.get_active_block())
        self.assertEqual(self.router.mac_auth_mode, 0)
        self.assertNotIn(PROJECTOR, self.router.mac_auth_entries)
        self.assertIsNotNone(self.db.get_active_suppression(self.t0))
        event = self.db.recent_events()[0]
        self.assertEqual(event["event_type"], "manual_skip")
        self.assertEqual(event["actor_name"], "Luis")
        self.assertEqual(event["source"], "script")

    def test_router_failure_does_not_create_block(self):
        self.router.fail_add = True
        result = self.service.check_cycle(now=self.t0)
        self.assertEqual(result["action"], "error")
        self.assertIsNone(self.db.get_active_block())

    def test_router_failure_on_connectivity_returns_error(self):
        self.router.fail_get = True
        result = self.service.check_cycle(now=self.t0)
        self.assertEqual(result["action"], "error")
        self.assertIsNone(self.db.get_active_block())

    def test_allow_mode_is_rejected(self):
        self.router.mac_auth_mode = 2
        result = self.service.check_cycle(now=self.t0)
        self.assertEqual(result["action"], "error")
        self.assertEqual(self.router.mac_auth_mode, 2)
        self.assertIsNone(self.db.get_active_block())

    def test_dry_run_does_not_touch_router_or_audit(self):
        result = self.service.check_cycle(now=self.t0, dry_run=True)
        self.assertEqual(result["action"], "dry_run_block")
        self.assertEqual(self.router.mac_auth_mode, 0)
        self.assertNotIn(PROJECTOR, self.router.mac_auth_entries)
        self.assertIsNone(self.db.get_active_block())
        self.assertEqual(self.db.recent_events(), [])

    def test_status_reports_active_block_and_devices(self):
        self.service.check_cycle(now=self.t0)
        status = self.service.get_status(now=self.t0 + timedelta(minutes=10))
        self.assertIsNotNone(status["active_block"])
        self.assertTrue(status["devices"]["projector"]["connected"])
        self.assertTrue(status["devices"]["tablet"]["connected"])
        self.assertEqual(status["active_block"]["remaining_seconds"], 6600)

    def test_manual_block_creates_manual_audit_event(self):
        actor = ActorContext(name="Carlos", ip="192.168.1.70", source="script")
        result = self.service.manual_block(actor, reason="Necesario", now=self.t0)
        self.assertTrue(result["ok"])
        event = self.db.recent_events()[0]
        self.assertEqual(event["event_type"], "block")
        self.assertEqual(event["trigger"], "manual")
        self.assertEqual(event["actor_name"], "Carlos")
        self.assertIn(PROJECTOR, self.router.mac_auth_entries)

    def test_manual_block_custom_minutes(self):
        actor = ActorContext(name="Carlos", ip="192.168.1.70", source="script")
        result = self.service.manual_block(
            actor,
            reason="Solo 30 minutos",
            duration_minutes=30,
            now=self.t0,
        )
        self.assertTrue(result["ok"])
        self.assertIn("30 minutos", result["duration_label"])
        active = self.db.get_active_block()
        self.assertEqual(
            datetime.fromisoformat(active["planned_end_at"]),
            self.t0 + timedelta(minutes=30),
        )
        self.assertIn("30 minutos", self.db.recent_events()[0]["message"])

    def test_manual_block_rest_of_day(self):
        actor = ActorContext(name="Carlos", source="script")
        result = self.service.manual_block(
            actor,
            until_end_of_day=True,
            now=self.t0,
        )
        self.assertTrue(result["ok"])
        active = self.db.get_active_block()
        expected = self.service.next_local_midnight(self.t0)
        self.assertEqual(datetime.fromisoformat(active["planned_end_at"]), expected)
        self.assertIn("resto del día", result["duration_label"])

    def test_manual_block_requires_both_connected_only_when_requested(self):
        self.router.clients = [ClientInfo(PROJECTOR, "192.168.1.27", "5G", True)]
        actor = ActorContext(name="Carlos", source="script")
        with self.assertRaises(ValueError):
            self.service.manual_block(
                actor, now=self.t0, require_both_connected=True
            )
        self.assertIsNone(self.db.get_active_block())
        self.assertNotIn(PROJECTOR, self.router.mac_auth_entries)

    def test_manual_block_offline_device_without_special_rule(self):
        # El proyector puede bloquearse sin exigir que la tablet esté conectada.
        self.router.clients = [ClientInfo(PROJECTOR, "192.168.1.27", "5G", True)]
        actor = ActorContext(name="Carlos", source="script")
        result = self.service.manual_block(
            actor, duration_minutes=15, device_keys=["projector"], now=self.t0
        )
        self.assertTrue(result["ok"])
        active = self.db.get_active_block()
        self.assertEqual(active["mac"], PROJECTOR)
        self.assertIn(PROJECTOR, self.router.mac_auth_entries)

    def test_manual_block_force_without_both_connected(self):
        self.router.clients = [ClientInfo(PROJECTOR, "192.168.1.27", "5G", True)]
        actor = ActorContext(name="Carlos", source="script")
        result = self.service.manual_block(
            actor,
            duration_minutes=15,
            require_both_connected=False,
            now=self.t0,
        )
        self.assertTrue(result["ok"])
        self.assertIsNotNone(self.db.get_active_block())

    def test_manual_block_already_active(self):
        actor = ActorContext(name="Carlos", source="script")
        first = self.service.manual_block(actor, now=self.t0)
        second = self.service.manual_block(actor, now=self.t0 + timedelta(minutes=5))
        self.assertTrue(first["ok"])
        self.assertTrue(second["already_active"])
        self.assertEqual(len(self.db.recent_blocks()), 1)

    def test_unblock_for_minutes_resumes_automation_after_deadline(self):
        self.service.check_cycle(now=self.t0)
        actor = ActorContext(name="Ana", source="script")
        result = self.service.unblock_for_day(
            actor,
            duration_minutes=30,
            now=self.t0 + timedelta(minutes=30),
        )
        self.assertTrue(result["ok"])
        self.assertEqual(result["suppression_mode"], "minutes")
        suppression = self.db.get_active_suppression(
            self.t0 + timedelta(minutes=31)
        )
        self.assertIsNotNone(suppression)
        until = datetime.fromisoformat(suppression["suppress_until"])
        self.assertEqual(until, self.t0 + timedelta(minutes=60))

        blocked = self.service.check_cycle(now=self.t0 + timedelta(minutes=45))
        self.assertEqual(blocked["action"], "suppressed")
        self.assertNotIn(PROJECTOR, self.router.mac_auth_entries)

        blocked = self.service.check_cycle(now=self.t0 + timedelta(minutes=61))
        self.assertEqual(blocked["action"], "blocked")
        self.assertIn(PROJECTOR, self.router.mac_auth_entries)

    def test_active_block_is_reapplied_if_router_lost_it(self):
        self.service.check_cycle(now=self.t0)
        # Simula un reinicio del router que borra la configuración de MAC Auth.
        self.router.mac_auth_mode = 0
        self.router.mac_auth_entries.clear()
        result = self.service.check_cycle(now=self.t0 + timedelta(minutes=30))
        self.assertEqual(result["action"], "active_block")
        self.assertEqual(self.router.mac_auth_mode, 1)
        self.assertIn(PROJECTOR, self.router.mac_auth_entries)

    def test_release_failure_keeps_block_active(self):
        self.service.check_cycle(now=self.t0)
        self.router.fail_remove = True
        with self.assertRaises(RouterError):
            self.service.process_expirations(now=self.t0 + timedelta(hours=2))
        self.assertIsNotNone(self.db.get_active_block())
        event = self.db.recent_events()[0]
        self.assertEqual(event["event_type"], "unblock_error")
        self.assertEqual(event["trigger"], "auto_expiry")
        self.assertIn("No se confirmó el desbloqueo", event["message"])

    def test_manual_unblock_failure_records_event_without_suppression(self):
        self.service.check_cycle(now=self.t0)
        actor = ActorContext(name="Ana", source="dashboard")
        self.router.fail_remove = True

        with self.assertRaises(RouterError):
            self.service.unblock_for_day(actor, now=self.t0 + timedelta(minutes=5))

        self.assertIsNotNone(self.db.get_active_block())
        self.assertIsNone(
            self.db.get_active_suppression(self.t0 + timedelta(minutes=5))
        )
        event = self.db.recent_events()[0]
        self.assertEqual(event["event_type"], "unblock_error")
        self.assertEqual(event["trigger"], "manual")
        self.assertEqual(event["actor_name"], "Ana")
        self.assertIn("revisa la lista deny", event["message"].lower())

    def test_manual_unblock_reports_progress_for_both_bands(self):
        self.service.check_cycle(now=self.t0)
        actor = ActorContext(name="Ana", source="dashboard")
        events: list[dict] = []

        result = self.service.unblock_for_day(
            actor,
            now=self.t0 + timedelta(minutes=5),
            progress=events.append,
        )

        self.assertTrue(result["verified"])
        self.assertEqual(result["bands_verified"], ["2.4G", "5G"])
        self.assertTrue(result["verification"]["verified"])
        self.assertEqual(events[-1]["percent"], 100)
        self.assertEqual(events[-1]["phase"], "completado")
        messages = " ".join(event["message"] for event in events)
        self.assertIn("2.4 GHz", messages)
        self.assertIn("5 GHz", messages)
        percentages = [event["percent"] for event in events]
        self.assertEqual(percentages, sorted(percentages))

    def test_edit_now_failure_records_event_and_keeps_block(self):
        actor = ActorContext(name="Ana", source="dashboard")
        block = self.service.manual_block(actor, now=self.t0, duration_minutes=120)
        self.router.fail_remove = True

        with self.assertRaises(RouterError):
            self.service.edit_active_block(
                actor,
                block_id=block["block_id"],
                mode="now",
                now=self.t0 + timedelta(minutes=5),
            )

        self.assertIsNotNone(self.db.get_active_block())
        event = self.db.recent_events()[0]
        self.assertEqual(event["event_type"], "unblock_error")
        self.assertEqual(event["trigger"], "edited_now")

    # ------------------------------------------------------------------
    # Edición / programación del bloqueo
    # ------------------------------------------------------------------
    def test_edit_active_block_minutes_and_now(self):
        actor = ActorContext(name="Elena", source="dashboard")
        block = self.service.manual_block(actor, now=self.t0, duration_minutes=120)
        block_id = block["block_id"]

        changed = self.service.edit_active_block(
            actor,
            block_id=block_id,
            mode="minutes",
            duration_minutes=10,
            now=self.t0 + timedelta(minutes=5),
        )
        self.assertTrue(changed["ok"])
        active = self.db.get_block(block_id)
        self.assertEqual(
            datetime.fromisoformat(active["planned_end_at"]),
            self.t0 + timedelta(minutes=15),
        )
        self.assertEqual(self.db.recent_events()[0]["event_type"], "block_edit")

        ended = self.service.edit_active_block(
            actor,
            block_id=block_id,
            mode="now",
            reason="Se terminó antes",
            now=self.t0 + timedelta(minutes=6),
        )
        self.assertTrue(ended["ok"])
        self.assertIsNone(self.db.get_active_block())
        self.assertNotIn(PROJECTOR, self.router.mac_auth_entries)
        self.assertEqual(self.router.mac_auth_mode, 0)
        self.assertTrue(self.db.get_state("autoblock_cooldown_until"))

    def test_edit_active_block_datetime(self):
        actor = ActorContext(name="Elena", source="dashboard")
        block = self.service.manual_block(actor, now=self.t0, duration_minutes=120)
        changed = self.service.edit_active_block(
            actor,
            block_id=block["block_id"],
            mode="datetime",
            end_at_local="2026-12-06T16:30",
            now=self.t0 + timedelta(minutes=10),
        )
        self.assertTrue(changed["ok"])
        active = self.db.get_block(block["block_id"])
        self.assertEqual(
            datetime.fromisoformat(active["planned_end_at"]),
            datetime(2026, 12, 6, 21, 30, tzinfo=timezone.utc),
        )

    # ------------------------------------------------------------------
    # Cambio de MAC de la tablet
    # ------------------------------------------------------------------
    def test_mac_candidates_and_update_follow_parental_device(self):
        actor = ActorContext(name="Marta", ip="192.168.1.80", source="dashboard")
        self.router.clients = [
            ClientInfo(PROJECTOR, "192.168.1.15", "5G", True),
        ]
        self.router.network_devices = [
            NetworkDevice("iPad de Marta", "192.168.1.50", "AA:BB:CC:DD:EE:01"),
            NetworkDevice("iPhone", "192.168.1.51", "AA:BB:CC:DD:EE:02"),
        ]
        self.service.create_parental_rule(
            actor,
            device_key="tablet",
            name="Tarde",
            days=[6],
            start_minute=14 * 60,
            end_minute=16 * 60,
            now=self.t0,
        )
        self.assertIn(TABLET, self.router.mac_auth_entries)

        found = self.service.find_mac_candidates("tablet", now=self.t0)
        self.assertFalse(found["connected"])
        self.assertEqual(len(found["candidates"]), 1)
        self.assertEqual(found["candidates"][0]["mac"], "AA:BB:CC:DD:EE:01")

        result = self.service.update_device_mac(
            actor,
            device_key="tablet",
            new_mac="AA:BB:CC:DD:EE:01",
            detected_name="iPad de Marta",
            detected_ip="192.168.1.50",
            now=self.t0,
        )
        self.assertTrue(result["ok"])
        self.assertEqual(
            self.service.config.devices["tablet"].mac_normalized,
            "AA:BB:CC:DD:EE:01",
        )
        self.assertNotIn(TABLET, self.router.mac_auth_entries)
        self.assertIn("AA:BB:CC:DD:EE:01", self.router.mac_auth_entries)
        self.assertEqual(self.db.recent_mac_changes()[0]["new_mac"], "AA:BB:CC:DD:EE:01")

        second = self.service.update_device_mac(
            actor,
            device_key="tablet",
            new_mac="AA:BB:CC:DD:EE:03",
            now=self.t0 + timedelta(days=3),
        )
        self.assertTrue(second["ok"])
        management = self.service.get_mac_management("tablet", now=self.t0 + timedelta(days=3))
        self.assertEqual(management["stats"]["total_changes"], 2)
        self.assertEqual(management["stats"]["average_days"], 3.0)
        status = self.service.get_status(now=self.t0 + timedelta(days=3))
        self.assertEqual(
            status["devices"]["tablet"]["mac"], "AA:BB:CC:DD:EE:03"
        )

    def test_check_cycle_auto_updates_tablet_mac_from_connected_match(self):
        new_mac = "AA:BB:CC:DD:EE:20"
        self.router.clients = [
            ClientInfo(PROJECTOR, "192.168.1.15", "5G", True),
            ClientInfo(new_mac, "192.168.1.50", "5G", True),
        ]
        self.router.network_devices = [
            NetworkDevice("iPad de Johan", "192.168.1.50", new_mac),
        ]

        result = self.service.check_cycle(now=self.t0)

        self.assertEqual(
            self.service.config.devices["tablet"].mac_normalized, new_mac
        )
        changes = self.db.recent_mac_changes()
        self.assertEqual(len(changes), 1)
        self.assertEqual(changes[0]["old_mac"], TABLET)
        self.assertEqual(changes[0]["new_mac"], new_mac)
        self.assertEqual(changes[0]["detected_name"], "iPad de Johan")
        self.assertEqual(changes[0]["source"], "scheduler")
        self.assertIn("ipad de johan", changes[0]["reason"].lower())

        events = [
            event
            for event in self.db.recent_events()
            if event["event_type"] == "mac_change"
        ]
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["trigger"], "auto")
        self.assertEqual(events[0]["actor_name"], "sistema")
        self.assertEqual(events[0]["source"], "scheduler")
        self.assertEqual(result["action"], "blocked")
        status = self.service.get_status(now=self.t0)
        self.assertTrue(status["devices"]["tablet"]["connected"])

    def test_check_cycle_does_not_auto_update_current_connected_tablet(self):
        new_mac = "AA:BB:CC:DD:EE:21"
        self.router.clients = both_devices() + [
            ClientInfo(new_mac, "192.168.1.50", "5G", True)
        ]
        self.router.network_devices = [
            NetworkDevice("iPad de Johan", "192.168.1.50", new_mac),
        ]

        result = self.service.check_cycle(now=self.t0)

        self.assertEqual(self.service.config.devices["tablet"].mac_normalized, TABLET)
        self.assertEqual(self.db.recent_mac_changes(), [])
        self.assertEqual(result["action"], "blocked")

    def test_check_cycle_ignores_disconnected_keyword_device(self):
        new_mac = "AA:BB:CC:DD:EE:22"
        self.router.clients = [
            ClientInfo(PROJECTOR, "192.168.1.15", "5G", True),
        ]
        self.router.network_devices = [
            NetworkDevice("iPad de Johan", "192.168.1.50", new_mac),
        ]

        result = self.service.check_cycle(now=self.t0)

        self.assertEqual(self.service.config.devices["tablet"].mac_normalized, TABLET)
        self.assertEqual(self.db.recent_mac_changes(), [])
        self.assertEqual(result["action"], "not_both_connected")

    def test_check_cycle_skips_ambiguous_keyword_devices(self):
        self.router.clients = [
            ClientInfo(PROJECTOR, "192.168.1.15", "5G", True),
            ClientInfo("AA:BB:CC:DD:EE:23", "192.168.1.50", "5G", True),
            ClientInfo("AA:BB:CC:DD:EE:24", "192.168.1.51", "5G", True),
        ]
        self.router.network_devices = [
            NetworkDevice("iPad de Johan", "192.168.1.50", "AA:BB:CC:DD:EE:23"),
            NetworkDevice("Johan TV", "192.168.1.51", "AA:BB:CC:DD:EE:24"),
        ]

        result = self.service.check_cycle(now=self.t0)

        self.assertEqual(self.service.config.devices["tablet"].mac_normalized, TABLET)
        self.assertEqual(self.db.recent_mac_changes(), [])
        self.assertEqual(result["action"], "not_both_connected")

    def test_check_cycle_dry_run_does_not_auto_update_mac(self):
        new_mac = "AA:BB:CC:DD:EE:25"
        self.router.clients = [
            ClientInfo(PROJECTOR, "192.168.1.15", "5G", True),
            ClientInfo(new_mac, "192.168.1.50", "5G", True),
        ]
        self.router.network_devices = [
            NetworkDevice("iPad de Johan", "192.168.1.50", new_mac),
        ]

        self.service.check_cycle(now=self.t0, dry_run=True)

        self.assertEqual(self.service.config.devices["tablet"].mac_normalized, TABLET)
        self.assertEqual(self.db.recent_mac_changes(), [])

    def test_manual_mac_candidates_match_johan_keyword(self):
        new_mac = "AA:BB:CC:DD:EE:26"
        self.router.clients = [
            ClientInfo(PROJECTOR, "192.168.1.15", "5G", True),
        ]
        self.router.network_devices = [
            NetworkDevice("Tablet de Johan", "192.168.1.50", new_mac),
        ]

        found = self.service.find_mac_candidates("tablet", now=self.t0)

        self.assertEqual(
            [candidate["mac"] for candidate in found["candidates"]],
            [new_mac],
        )

    def test_check_cycle_auto_update_reapplies_active_parental_rule(self):
        actor = ActorContext(name="Marta", source="dashboard")
        self.service.create_parental_rule(
            actor,
            device_key="tablet",
            name="Tarde",
            days=[6],
            start_minute=14 * 60,
            end_minute=16 * 60,
            now=self.t0,
        )
        self.assertIn(TABLET, self.router.mac_auth_entries)

        new_mac = "AA:BB:CC:DD:EE:27"
        self.router.clients = [
            ClientInfo(PROJECTOR, "192.168.1.15", "5G", True),
            ClientInfo(new_mac, "192.168.1.50", "5G", True),
        ]
        self.router.network_devices = [
            NetworkDevice("iPad de Johan", "192.168.1.50", new_mac),
        ]

        result = self.service.check_cycle(now=self.t0)

        self.assertEqual(
            self.service.config.devices["tablet"].mac_normalized, new_mac
        )
        self.assertIn(new_mac, self.router.mac_auth_entries)
        self.assertNotIn(TABLET, self.router.mac_auth_entries)
        self.assertEqual(result["action"], "blocked")

    # ------------------------------------------------------------------
    # Reglas parentales
    # ------------------------------------------------------------------
    def test_parental_rule_active_skip_and_delete(self):
        actor = ActorContext(name="Marta", source="dashboard")
        rule = self.service.create_parental_rule(
            actor,
            device_key="tablet",
            name="Tarde",
            days=[6],
            start_minute=14 * 60,
            end_minute=16 * 60,
            now=self.t0,
        )
        self.assertTrue(rule["active_now"])
        self.assertEqual(self.router.mac_auth_mode, 1)
        self.assertIn(TABLET, self.router.mac_auth_entries)

        status = self.service.get_parental_status(now=self.t0)
        self.assertEqual(status["stats"]["active_now_count"], 1)

        skipped = self.service.set_parental_skip(
            actor, rule["id"], True, now=self.t0
        )
        self.assertTrue(skipped["skipped_today"])
        self.assertNotIn(TABLET, self.router.mac_auth_entries)
        self.assertEqual(self.router.mac_auth_mode, 0)

        restored = self.service.set_parental_skip(
            actor, rule["id"], False, now=self.t0
        )
        self.assertFalse(restored["skipped_today"])
        self.assertIn(TABLET, self.router.mac_auth_entries)

        self.service.delete_parental_rule(actor, rule["id"], now=self.t0)
        self.assertNotIn(TABLET, self.router.mac_auth_entries)
        self.assertEqual(self.router.mac_auth_mode, 0)
        sessions = self.db.parental_sessions_since(
            self.t0 - timedelta(days=1)
        )
        self.assertEqual(len(sessions), 2)
        self.assertTrue(all(s["device_key"] == "tablet" for s in sessions))

    def test_scheduled_unblock_reports_parental_overlap(self):
        actor = ActorContext(name="Marta", source="dashboard")
        rule = self.service.create_parental_rule(
            actor,
            device_key="tablet",
            name="Tarde",
            days=[6],
            start_minute=14 * 60,
            end_minute=20 * 60,
            now=self.t0,
        )
        self.assertIn(TABLET, self.router.mac_auth_entries)

        block = self.service.manual_block(
            actor,
            duration_minutes=60,
            device_keys=["tablet"],
            now=self.t0,
        )
        block_id = block["block_id"]
        expired = self.service.process_expirations(
            now=self.t0 + timedelta(minutes=61)
        )

        self.assertEqual(len(expired), 1)
        self.assertTrue(expired[0]["unblocked"])
        self.assertTrue(expired[0]["still_blocked_by_parental"])
        self.assertEqual(expired[0]["parental_rule_names"], ["Tarde"])
        self.assertIsNotNone(self.db.get_block(block_id)["ended_at"])
        self.assertNotIn(
            block_id,
            [int(item["id"]) for item in self.db.get_active_blocks()],
        )
        self.assertIn(TABLET, self.router.mac_auth_entries)
        self.assertEqual(self.router.mac_auth_mode, 1)

        events = self.db.recent_events()
        self.assertEqual(events[0]["event_type"], "unblock_denied")
        self.assertEqual(events[0]["block_id"], block_id)
        self.assertEqual(events[0]["trigger"], "parental_rule")
        self.assertIn("Desbloqueo denegado", events[0]["message"])
        self.assertIn("'Tarde'", events[0]["message"])
        self.assertIn("Deny", events[0]["message"])
        self.assertEqual(events[1]["event_type"], "unblock")

        second = self.service.manual_block(
            actor,
            duration_minutes=1,
            device_keys=["tablet"],
            now=self.t0 + timedelta(minutes=62),
        )
        cycle = self.service.check_cycle(now=self.t0 + timedelta(minutes=63))
        self.assertEqual(cycle["action"], "just_unblocked")
        self.assertIn("Desbloqueo denegado", cycle["message"])
        self.assertIn("Tablet", cycle["message"])
        self.assertEqual(self.router.mac_auth_mode, 1)
        self.assertIn(TABLET, self.router.mac_auth_entries)
        self.assertIsNotNone(self.db.get_block(second["block_id"])["ended_at"])

        self.service.set_parental_rule_enabled(
            actor,
            rule["id"],
            False,
            now=self.t0 + timedelta(minutes=64),
        )
        self.assertNotIn(TABLET, self.router.mac_auth_entries)
        self.assertEqual(self.router.mac_auth_mode, 0)

    def test_parental_overnight_rule_and_coexistence_with_block(self):
        actor = ActorContext(name="Marta", source="dashboard")
        # Domingo 00:30 local; la regla empezó el sábado 23:00.
        overnight_moment = datetime(2026, 12, 6, 5, 30, tzinfo=timezone.utc)
        rule = self.service.create_parental_rule(
            actor,
            device_key="tablet",
            name="Noche",
            days=[5],
            start_minute=23 * 60,
            end_minute=60,
            now=self.t0,
        )
        result = self.service.process_parental(now=overnight_moment)
        self.assertIn(rule["id"], result["active_rule_ids"])
        self.assertIn(TABLET, self.router.mac_auth_entries)

        # Omitir hoy también debe cortar la cola después de medianoche.
        self.service.set_parental_skip(
            actor, rule["id"], True, now=overnight_moment
        )
        self.assertNotIn(TABLET, self.router.mac_auth_entries)
        self.service.set_parental_skip(
            actor, rule["id"], False, now=overnight_moment
        )
        self.assertIn(TABLET, self.router.mac_auth_entries)

        afternoon = self.service.create_parental_rule(
            actor,
            device_key="tablet",
            name="Tarde",
            days=[6],
            start_minute=14 * 60,
            end_minute=20 * 60,
            now=self.t0,
        )
        self.assertTrue(afternoon["active_now"])
        self.service.check_cycle(now=self.t0)
        self.assertIn(TABLET, self.router.mac_auth_entries)
        self.assertIn(PROJECTOR, self.router.mac_auth_entries)

        self.service.process_expirations(now=self.t0 + timedelta(hours=2))
        self.assertNotIn(PROJECTOR, self.router.mac_auth_entries)
        self.assertIn(TABLET, self.router.mac_auth_entries)
        self.assertEqual(self.router.mac_auth_mode, 1)

        self.service.delete_parental_rule(actor, afternoon["id"], now=self.t0)
        self.assertNotIn(TABLET, self.router.mac_auth_entries)
        self.assertEqual(self.router.mac_auth_mode, 0)

    # ------------------------------------------------------------------
    # Dispositivos múltiples y configuración interactiva
    # ------------------------------------------------------------------
    def test_devices_are_persisted_and_discovered(self):
        actor = ActorContext(name="Marta", source="dashboard")
        added = self.service.add_device(
            actor,
            name="Consola de juegos",
            mac="AA:BB:CC:DD:EE:10",
            now=self.t0,
        )
        key = added["key"]
        self.assertIn(key, self.service.config.devices)
        self.assertEqual(self.db.get_device(key)["name"], "Consola de juegos")

        self.router.network_devices = [
            NetworkDevice("Consola de juegos", "192.168.1.70", "AA:BB:CC:DD:EE:10"),
            NetworkDevice("iPad de Marta", "192.168.1.50", "AA:BB:CC:DD:EE:11"),
        ]
        self.router.clients = both_devices() + [
            ClientInfo("AA:BB:CC:DD:EE:10", "192.168.1.70", "5G", True)
        ]
        discovered = self.service.discover_devices(now=self.t0)
        self.assertTrue(any(item["device_key"] == key for item in discovered["connected"]))
        self.assertTrue(any(item["already_added"] for item in discovered["devices"]))

        # Una nueva instancia sobre la misma base recupera el dispositivo.
        second = AutomationService(self.config, self.db, FakeRouter())
        self.assertEqual(
            second.config.devices[key].mac_normalized, "AA:BB:CC:DD:EE:10"
        )

    def test_manual_block_multiple_devices_and_independent_unblock(self):
        actor = ActorContext(name="Marta", source="dashboard")
        added = self.service.add_device(
            actor,
            name="Consola",
            mac="AA:BB:CC:DD:EE:10",
            now=self.t0,
        )
        key = added["key"]
        result = self.service.manual_block(
            actor,
            duration_minutes=30,
            device_keys=["tablet", key],
            now=self.t0,
        )
        self.assertEqual(len(result["block_ids"]), 2)
        self.assertIn(TABLET, self.router.mac_auth_entries)
        self.assertIn("AA:BB:CC:DD:EE:10", self.router.mac_auth_entries)
        self.assertEqual(len(self.db.get_active_blocks()), 2)

        unblocked = self.service.unblock_for_day(
            actor,
            duration_minutes=10,
            device_keys=["tablet"],
            now=self.t0 + timedelta(minutes=5),
        )
        self.assertEqual(len(unblocked["block_ids"]), 1)
        self.assertNotIn(TABLET, self.router.mac_auth_entries)
        self.assertIn("AA:BB:CC:DD:EE:10", self.router.mac_auth_entries)
        self.assertEqual(self.router.mac_auth_mode, 1)
        suppression = self.db.get_active_suppression(
            self.t0 + timedelta(minutes=6), device_key="tablet"
        )
        self.assertIsNotNone(suppression)
        self.assertEqual(suppression["device_key"], "tablet")

    def test_other_device_block_does_not_prevent_auto_target_block(self):
        actor = ActorContext(name="Marta", source="dashboard")
        added = self.service.add_device(
            actor, name="Consola", mac="AA:BB:CC:DD:EE:10", now=self.t0
        )
        self.service.manual_block(
            actor,
            duration_minutes=30,
            device_keys=[added["key"]],
            now=self.t0,
        )
        result = self.service.check_cycle(now=self.t0 + timedelta(minutes=5))
        self.assertEqual(result["action"], "blocked")
        self.assertIn(PROJECTOR, self.router.mac_auth_entries)
        self.assertIn("AA:BB:CC:DD:EE:10", self.router.mac_auth_entries)

    def test_per_device_suppression_does_not_pause_auto_target(self):
        actor = ActorContext(name="Marta", source="dashboard")
        # No hay bloqueo activo: la supresión es solo para la tablet.
        self.service.unblock_for_day(
            actor,
            duration_minutes=30,
            device_keys=["tablet"],
            now=self.t0,
        )
        result = self.service.check_cycle(now=self.t0 + timedelta(minutes=1))
        self.assertEqual(result["action"], "blocked")
        self.assertIn(PROJECTOR, self.router.mac_auth_entries)

    def test_parental_rules_can_be_created_for_multiple_devices(self):
        actor = ActorContext(name="Marta", source="dashboard")
        rules = self.service.create_parental_rules(
            actor,
            device_keys=["projector", "tablet"],
            name="Noche",
            days=[6],
            start_minute=14 * 60,
            end_minute=20 * 60,
            now=self.t0,
        )
        self.assertEqual(len(rules), 2)
        self.assertEqual(
            {rule["device_key"] for rule in rules}, {"projector", "tablet"}
        )
        self.assertIn(PROJECTOR, self.router.mac_auth_entries)
        self.assertIn(TABLET, self.router.mac_auth_entries)
        status = self.service.get_parental_status(now=self.t0)
        self.assertEqual(status["stats"]["rules_count"], 2)
        self.assertEqual(status["stats"]["groups_count"], 1)
        self.assertEqual(status["stats"]["groups_active_now_count"], 1)
        self.assertEqual(status["groups"][0]["device_count"], 2)

    def test_parental_group_skip_update_and_delete_together(self):
        actor = ActorContext(name="Marta", source="dashboard")
        rules = self.service.create_parental_rules(
            actor,
            device_keys=["projector", "tablet"],
            name="Noche",
            days=[6],
            start_minute=14 * 60,
            end_minute=20 * 60,
            now=self.t0,
        )
        group_keys = {rule["group_key"] for rule in rules}
        self.assertEqual(len(group_keys), 1)
        group_key = rules[0]["group_key"]

        single_skip = self.service.set_parental_skip(
            actor, rules[0]["id"], True, now=self.t0
        )
        self.assertTrue(single_skip["skipped_today"])
        group = self.service.get_parental_status(now=self.t0)["groups"][0]
        self.assertEqual(group["status"], "active")
        self.assertTrue(group["any_skipped"])
        self.assertEqual(group["skipped_count"], 1)
        self.assertNotIn(PROJECTOR, self.router.mac_auth_entries)
        self.assertIn(TABLET, self.router.mac_auth_entries)

        skipped = self.service.set_parental_group_skip(
            actor, group_key, True, now=self.t0
        )
        self.assertEqual(skipped["count"], 2)
        self.assertTrue(all(rule["skipped_today"] for rule in skipped["rules"]))
        self.assertNotIn(PROJECTOR, self.router.mac_auth_entries)
        self.assertNotIn(TABLET, self.router.mac_auth_entries)
        group = self.service.get_parental_status(now=self.t0)["groups"][0]
        self.assertEqual(group["status"], "skipped")
        self.assertTrue(group["skipped_today"])

        restored = self.service.set_parental_group_skip(
            actor, group_key, False, now=self.t0
        )
        self.assertEqual(restored["count"], 2)
        self.assertTrue(all(not rule["skipped_today"] for rule in restored["rules"]))
        self.assertIn(PROJECTOR, self.router.mac_auth_entries)
        self.assertIn(TABLET, self.router.mac_auth_entries)

        updated = self.service.update_parental_group(
            actor,
            group_key,
            name="Noche nueva",
            days=[5],
            start_minute=22 * 60,
            end_minute=23 * 60,
            enabled=True,
            now=self.t0,
        )
        self.assertEqual(updated["count"], 2)
        self.assertEqual(
            {rule["name"] for rule in updated["rules"]}, {"Noche nueva"}
        )
        self.assertEqual({tuple(rule["days"]) for rule in updated["rules"]}, {(5,)})
        self.assertEqual(
            self.service.get_parental_status(now=self.t0)["groups"][0]["status"],
            "scheduled",
        )

        deleted = self.service.delete_parental_group(
            actor, group_key, now=self.t0
        )
        self.assertEqual(deleted["count"], 2)
        self.assertEqual(
            self.service.get_parental_status(now=self.t0)["rules"], []
        )

    def test_parental_group_update_adds_and_removes_devices(self):
        actor = ActorContext(name="Marta", source="dashboard")
        rules = self.service.create_parental_rules(
            actor,
            device_keys=["projector"],
            name="Noche",
            days=[6],
            start_minute=14 * 60,
            end_minute=20 * 60,
            now=self.t0,
        )
        group_key = rules[0]["group_key"]
        self.assertIn(PROJECTOR, self.router.mac_auth_entries)
        self.assertNotIn(TABLET, self.router.mac_auth_entries)

        added = self.service.update_parental_group(
            actor,
            group_key,
            name="Noche",
            days=[6],
            start_minute=14 * 60,
            end_minute=20 * 60,
            enabled=True,
            device_keys=["projector", "tablet"],
            now=self.t0,
        )
        self.assertEqual(added["count"], 2)
        self.assertEqual(
            {rule["device_key"] for rule in added["rules"]},
            {"projector", "tablet"},
        )
        self.assertIn(PROJECTOR, self.router.mac_auth_entries)
        self.assertIn(TABLET, self.router.mac_auth_entries)
        group = self.service.get_parental_status(now=self.t0)["groups"][0]
        self.assertEqual(group["device_count"], 2)
        self.assertEqual(len(group["rules"]), 2)

        removed = self.service.update_parental_group(
            actor,
            group_key,
            name="Noche",
            days=[6],
            start_minute=14 * 60,
            end_minute=20 * 60,
            enabled=True,
            device_keys=["tablet"],
            now=self.t0,
        )
        self.assertEqual(removed["count"], 1)
        self.assertEqual(removed["rules"][0]["device_key"], "tablet")
        self.assertNotIn(PROJECTOR, self.router.mac_auth_entries)
        self.assertIn(TABLET, self.router.mac_auth_entries)
        group = self.service.get_parental_status(now=self.t0)["groups"][0]
        self.assertEqual(group["device_count"], 1)

        deleted = self.service.delete_parental_group(
            actor, group_key, now=self.t0
        )
        self.assertEqual(deleted["count"], 1)
        self.assertNotIn(TABLET, self.router.mac_auth_entries)
        self.assertEqual(
            self.service.get_parental_status(now=self.t0)["rules"], []
        )
        event_types = [
            event["event_type"]
            for event in self.db.recent_parental_events()
        ]
        self.assertIn("created", event_types)
        self.assertIn("updated", event_types)
        self.assertIn("deleted", event_types)

    def test_parental_group_update_rejects_invalid_devices_without_changes(self):
        actor = ActorContext(name="Marta", source="dashboard")
        rules = self.service.create_parental_rules(
            actor,
            device_keys=["projector"],
            name="Noche",
            days=[6],
            start_minute=14 * 60,
            end_minute=20 * 60,
            now=self.t0,
        )
        group_key = rules[0]["group_key"]
        before_rules = self.db.list_parental_rules()
        before_events = self.db.recent_parental_events()
        before_router = set(self.router.mac_auth_entries)

        with self.assertRaises(ValueError):
            self.service.update_parental_group(
                actor,
                group_key,
                name="Noche cambiada",
                days=[6],
                start_minute=14 * 60,
                end_minute=20 * 60,
                enabled=True,
                device_keys=["projector", "no-existe"],
                now=self.t0,
            )
        self.assertEqual(self.db.list_parental_rules(), before_rules)
        self.assertEqual(self.db.recent_parental_events(), before_events)
        self.assertEqual(self.router.mac_auth_entries, before_router)

        with self.assertRaises(ValueError):
            self.service.update_parental_group(
                actor,
                group_key,
                name="Noche cambiada",
                days=[6],
                start_minute=14 * 60,
                end_minute=20 * 60,
                enabled=True,
                device_keys=[],
                now=self.t0,
            )
        self.assertEqual(self.db.list_parental_rules(), before_rules)
        self.assertEqual(self.db.recent_parental_events(), before_events)

    def test_legacy_parental_rules_are_grouped_by_creation(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "legacy-parental.db"
            connection = sqlite3.connect(path)
            connection.execute(
                """
                CREATE TABLE parental_rules (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    device_key TEXT NOT NULL,
                    name TEXT NOT NULL,
                    days TEXT NOT NULL,
                    start_minute INTEGER NOT NULL,
                    end_minute INTEGER NOT NULL,
                    enabled INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            rows = [
                ("projector", "Noche", "[6]", 840, 1200, "2026-12-01T00:00:00+00:00"),
                ("tablet", "Noche", "[6]", 840, 1200, "2026-12-01T00:00:00+00:00"),
                ("tablet", "Tarde", "[6]", 1080, 1200, "2026-12-02T00:00:00+00:00"),
            ]
            connection.executemany(
                """
                INSERT INTO parental_rules (
                    device_key, name, days, start_minute, end_minute,
                    enabled, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, 1, ?, ?)
                """,
                [
                    (device, name, days, start, end, created, created)
                    for device, name, days, start, end, created in rows
                ],
            )
            connection.commit()
            connection.close()

            db = Database(path)
            db.init_schema()
            migrated = db.list_parental_rules()
            self.assertEqual(migrated[0]["group_key"], migrated[1]["group_key"])
            self.assertNotEqual(migrated[0]["group_key"], migrated[2]["group_key"])
            db.close()

    def test_schedule_reports_blocked_devices_and_upcoming_unblock(self):
        actor = ActorContext(name="Marta", source="dashboard")
        self.service.manual_block(
            actor, duration_minutes=60, device_keys=["projector"], now=self.t0
        )
        schedule = self.service.get_schedule(now=self.t0)

        self.assertEqual(schedule["blocked_count"], 1)
        blocked = schedule["blocked_devices"][0]
        self.assertEqual(blocked["device_name"], "Proyector")
        self.assertEqual(blocked["next_unblock_time_local"], "16:00")
        self.assertTrue(blocked["next_unblock_today"])
        self.assertFalse(blocked["pending_unblock"])
        self.assertEqual(blocked["sources"][0]["label"], "Bloqueo manual")

        self.assertEqual(schedule["today_unblocks"], 1)
        self.assertEqual(schedule["today_blocks"], 0)
        self.assertEqual(schedule["upcoming"][0]["kind"], "unblock")
        self.assertEqual(
            schedule["upcoming"][0]["source_label"], "Fin de bloqueo manual"
        )

    def test_schedule_includes_parental_blocks_and_today_starts(self):
        actor = ActorContext(name="Marta", source="dashboard")
        self.service.create_parental_rule(
            actor,
            device_key="tablet",
            name="Tarde",
            days=[6],
            start_minute=14 * 60,
            end_minute=16 * 60,
            now=self.t0,
        )
        self.service.create_parental_rule(
            actor,
            device_key="projector",
            name="Noche",
            days=[6],
            start_minute=18 * 60,
            end_minute=20 * 60,
            now=self.t0,
        )
        schedule = self.service.get_schedule(now=self.t0)

        self.assertEqual(
            {item["device_name"] for item in schedule["blocked_devices"]},
            {"Tablet"},
        )
        tablet = schedule["blocked_devices"][0]
        self.assertEqual(tablet["sources"][0]["kind"], "parental")
        self.assertEqual(tablet["next_unblock_time_local"], "16:00")
        self.assertFalse(tablet["has_manual_block"])

        events = [
            (item["kind"], item["device_name"], item["time_local"])
            for item in schedule["upcoming"]
        ]
        self.assertIn(("unblock", "Tablet", "16:00"), events)
        self.assertIn(("block", "Proyector", "18:00"), events)
        self.assertIn(("unblock", "Proyector", "20:00"), events)
        self.assertEqual(schedule["today_blocks"], 1)
        self.assertEqual(schedule["today_unblocks"], 2)

    def test_public_schedule_hides_mac_and_internal_ids(self):
        actor = ActorContext(name="Marta", source="dashboard")
        self.service.manual_block(
            actor, duration_minutes=30, device_keys=["tablet"], now=self.t0
        )
        public = self.service.get_public_schedule(now=self.t0)

        blocked = public["blocked_devices"][0]
        self.assertEqual(blocked["device_name"], "Tablet")
        self.assertNotIn("mac", blocked)
        self.assertNotIn("block_ids", blocked)
        self.assertNotIn("rule_id", blocked["sources"][0])
        self.assertNotIn("mac", public["upcoming"][0])

    def test_schedule_does_not_announce_unblock_still_blocked_by_other_source(self):
        actor = ActorContext(name="Marta", source="dashboard")
        self.service.create_parental_rule(
            actor,
            device_key="tablet",
            name="Tarde",
            days=[6],
            start_minute=14 * 60,
            end_minute=16 * 60,
            now=self.t0,
        )
        self.service.manual_block(
            actor,
            duration_minutes=180,
            device_keys=["tablet"],
            now=self.t0,
        )
        schedule = self.service.get_schedule(now=self.t0)

        tablet = schedule["blocked_devices"][0]
        self.assertEqual(tablet["next_unblock_time_local"], "18:00")
        tablet_events = [
            item
            for item in schedule["upcoming"]
            if item["device_name"] == "Tablet"
        ]
        self.assertEqual(len(tablet_events), 1)
        self.assertEqual(tablet_events[0]["kind"], "unblock")
        self.assertEqual(tablet_events[0]["time_local"], "18:00")
        self.assertIn("Fin de bloqueo manual", tablet_events[0]["source_label"])

    def test_schedule_marks_rest_of_day_unblock_as_24_00(self):
        actor = ActorContext(name="Marta", source="dashboard")
        self.service.manual_block(
            actor, until_end_of_day=True, device_keys=["projector"], now=self.t0
        )
        schedule = self.service.get_schedule(now=self.t0)

        blocked = schedule["blocked_devices"][0]
        self.assertEqual(blocked["next_unblock_time_local"], "24:00")
        self.assertTrue(blocked["next_unblock_today"])
        self.assertEqual(schedule["upcoming"][0]["time_local"], "24:00")

    def test_settings_update_persists_and_applies(self):
        actor = ActorContext(name="Marta", source="dashboard")
        result = self.service.update_settings(
            actor,
            {
                "automation_dry_run": True,
                "check_interval_minutes": 7,
                "block_duration_hours": 0.5,
                "target_device": "tablet",
                "monitored_devices": ["projector", "tablet"],
                "timezone": "America/Bogota",
                "router_timeout_seconds": 20,
                "router_base_url": "https://192.168.1.1:8000",
                "router_verify_tls": False,
                "mac_auth_ssid_index": 0,
                "automation_enabled": True,
            },
            now=self.t0,
        )
        self.assertTrue(result["ok"])
        self.assertEqual(self.service.config.check_interval_minutes, 7)
        self.assertEqual(self.service.config.target_device, "tablet")
        self.assertTrue(self.service.config.automation_dry_run)
        self.assertEqual(self.db.get_setting("check_interval_minutes"), "7")

        second = AutomationService(self.config, self.db, FakeRouter())
        self.assertEqual(second.config.check_interval_minutes, 7)
        self.assertEqual(second.config.target_device, "tablet")

        with self.assertRaises(ValueError):
            self.service.update_settings(
                actor, {"timezone": "No/Existe"}, now=self.t0
            )
        with self.assertRaises(ValueError):
            self.service.update_settings(
                actor, {"target_device": "inexistente"}, now=self.t0
            )
        with self.assertRaises(ValueError):
            self.service.update_settings(
                actor, {"monitored_devices": ["inexistente"]}, now=self.t0
            )

    def test_settings_reject_ssid_change_with_active_block(self):
        actor = ActorContext(name="Marta", source="dashboard")
        self.service.manual_block(
            actor, duration_minutes=30, device_keys=["projector"], now=self.t0
        )
        with self.assertRaises(ValueError):
            self.service.update_settings(
                actor, {"mac_auth_ssid_index": 1}, now=self.t0
            )

    def test_expiration_cooldown_only_applies_to_auto_target(self):
        actor = ActorContext(name="Marta", source="dashboard")
        added = self.service.add_device(
            actor, name="Consola", mac="AA:BB:CC:DD:EE:10", now=self.t0
        )
        self.service.manual_block(
            actor,
            duration_minutes=10,
            device_keys=[added["key"]],
            now=self.t0,
        )
        self.service.process_expirations(now=self.t0 + timedelta(minutes=11))
        self.assertIn(
            self.db.get_state("autoblock_cooldown_until"), (None, "")
        )

        self.service.manual_block(
            actor,
            duration_minutes=10,
            device_keys=["projector"],
            now=self.t0 + timedelta(minutes=12),
        )
        self.service.process_expirations(now=self.t0 + timedelta(minutes=23))
        self.assertTrue(self.db.get_state("autoblock_cooldown_until"))

    def test_device_delete_guards_rules_and_target(self):
        actor = ActorContext(name="Marta", source="dashboard")
        added = self.service.add_device(
            actor, name="Consola", mac="AA:BB:CC:DD:EE:10", now=self.t0
        )
        key = added["key"]
        self.service.create_parental_rule(
            actor,
            device_key=key,
            name="Tarde",
            days=[6],
            start_minute=14 * 60,
            end_minute=16 * 60,
            now=self.t0,
        )
        with self.assertRaises(ValueError):
            self.service.delete_device(actor, device_key=key, now=self.t0)
        self.service.delete_parental_rule(
            actor,
            self.service.get_parental_status(now=self.t0)["rules"][0]["id"],
            now=self.t0,
        )
        deleted = self.service.delete_device(actor, device_key=key, now=self.t0)
        self.assertTrue(deleted["ok"])
        self.assertNotIn(key, self.service.config.devices)
        with self.assertRaises(ValueError):
            self.service.delete_device(
                actor, device_key=self.service.config.target_device, now=self.t0
            )


if __name__ == "__main__":
    unittest.main()
