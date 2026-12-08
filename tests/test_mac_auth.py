"""Pruebas del coordinador de la lista Deny de MAC Authentication."""

from __future__ import annotations

import unittest

from app.db import Database
from app.mac_auth import MacAuthCoordinator
from app.router import RouterError
from app.utils import normalize_mac


class FakeRouter:
    def __init__(self):
        self.mode = 0
        self.entries: set[str] = set()
        self.fail_add = False
        self.fail_remove = False

    def get_mac_auth_snapshot(self, ssid_index: int = 0) -> dict:
        return {
            "ssid_index": ssid_index,
            "mode": self.mode,
            "deny_entries": sorted(self.entries),
            "allow_entries": [],
        }

    def get_mac_auth_entries(
        self, mode: int | None = None, ssid_index: int = 0
    ) -> list[str]:
        effective = self.mode if mode is None else int(mode)
        if effective in {0, 1}:
            return sorted(self.entries)
        return []

    def set_mac_auth_mode(self, mode: int, ssid_index: int = 0) -> None:
        if mode not in {0, 1, 2}:
            raise ValueError("modo inválido")
        self.mode = mode

    def prepare_mac_auth_block(self, mac: str, ssid_index: int = 0) -> dict:
        if self.fail_add:
            raise RouterError("no se pudo agregar")
        if self.mode == 2:
            raise RouterError("modo Allow")
        normalized = normalize_mac(mac)
        previous = self.mode
        changed = previous == 0
        if changed:
            self.mode = 1
        added = normalized not in self.entries
        self.entries.add(normalized)
        return {
            "mechanism": "mac_auth",
            "mac": normalized,
            "ssid_index": ssid_index,
            "previous_mode": previous,
            "changed_mode": changed,
            "added": added,
        }

    def release_mac_auth_block(self, mac: str, state: dict | None = None) -> bool:
        if self.fail_remove:
            raise RouterError("no se pudo eliminar")
        normalized = normalize_mac(mac)
        state = state or {}
        removed = normalized in self.entries
        self.entries.discard(normalized)
        if state.get("changed_mode", int(state.get("previous_mode", 0)) == 0):
            self.mode = int(state.get("previous_mode", 0))
        return removed


class MacAuthCoordinatorTests(unittest.TestCase):
    def setUp(self):
        self.db = Database(":memory:")
        self.db.init_schema()
        self.router = FakeRouter()
        self.coordinator = MacAuthCoordinator(self.router, self.db)

    def tearDown(self):
        self.db.close()

    def test_adds_and_restores_previous_mode(self):
        self.coordinator.reconcile(["AA:BB:CC:DD:EE:01"], reason="prueba")
        self.assertEqual(self.router.mode, 1)
        self.assertEqual(self.router.entries, {"AA:BB:CC:DD:EE:01"})

        self.coordinator.reconcile([], reason="fin")
        self.assertEqual(self.router.mode, 0)
        self.assertEqual(self.router.entries, set())

    def test_keeps_mode_until_last_mac_is_removed(self):
        self.coordinator.reconcile(
            ["AA:BB:CC:DD:EE:01", "AA:BB:CC:DD:EE:02"], reason="dos"
        )
        self.assertEqual(len(self.router.entries), 2)

        self.coordinator.reconcile(["AA:BB:CC:DD:EE:01"], reason="uno")
        self.assertEqual(self.router.mode, 1)
        self.assertEqual(self.router.entries, {"AA:BB:CC:DD:EE:01"})

        self.coordinator.reconcile([], reason="ninguno")
        self.assertEqual(self.router.mode, 0)
        self.assertEqual(self.router.entries, set())

    def test_rejects_unknown_entries_in_disabled_mode(self):
        self.router.entries.add("AA:BB:CC:DD:EE:99")
        with self.assertRaises(RouterError):
            self.coordinator.reconcile(["AA:BB:CC:DD:EE:01"])
        self.assertEqual(self.router.mode, 0)

    def test_rejects_allow_mode(self):
        self.router.mode = 2
        with self.assertRaises(RouterError):
            self.coordinator.reconcile(["AA:BB:CC:DD:EE:01"])

    def test_repairs_after_router_reset_using_saved_state(self):
        self.coordinator.reconcile(["AA:BB:CC:DD:EE:01"])
        # El router se reinicia y deja el modo en 0 pero conserva la entrada.
        self.router.mode = 0
        self.coordinator.reconcile(["AA:BB:CC:DD:EE:01"])
        self.assertEqual(self.router.mode, 1)
        self.assertEqual(self.router.entries, {"AA:BB:CC:DD:EE:01"})


if __name__ == "__main__":
    unittest.main()
