"""Pruebas del coordinador de la lista Deny de MAC Authentication."""

from __future__ import annotations

import json
import unittest

from app.db import Database
from app.mac_auth import MacAuthCoordinator, MacAuthVerificationError
from app.router import RouterError
from app.utils import normalize_mac


class FakeRouter:
    def __init__(self):
        self.mode = 0
        self.entries: set[str] = set()
        self.fail_add = False
        self.fail_remove = False

    def get_mac_auth_snapshot(
        self, ssid_index: int = 0, *, band: str = "5G"
    ) -> dict:
        return {
            "ssid_index": ssid_index,
            "band": band,
            "mode": self.mode,
            "deny_entries": sorted(self.entries),
            "allow_entries": [],
        }

    def get_mac_auth_entries(
        self,
        mode: int | None = None,
        ssid_index: int = 0,
        *,
        band: str = "5G",
    ) -> list[str]:
        effective = self.mode if mode is None else int(mode)
        if effective in {0, 1}:
            return sorted(self.entries)
        return []

    def set_mac_auth_mode(
        self, mode: int, ssid_index: int = 0, *, band: str = "5G"
    ) -> None:
        if mode not in {0, 1, 2}:
            raise ValueError("modo inválido")
        self.mode = mode

    def prepare_mac_auth_block(
        self, mac: str, ssid_index: int = 0, *, band: str = "5G"
    ) -> dict:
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
            "band": band,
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


class PerBandFakeRouter:
    """Router falso con listas Deny independientes para 2.4 GHz y 5 GHz."""

    def __init__(self):
        self.modes = {"2.4G": 0, "5G": 0}
        self.entries = {"2.4G": set(), "5G": set()}
        self.remove_attempts = {"2.4G": 0, "5G": 0}
        self.fail_remove_until = {"2.4G": 0, "5G": 0}

    def get_mac_auth_snapshot(
        self, ssid_index: int = 0, *, band: str = "5G"
    ) -> dict:
        return {
            "ssid_index": ssid_index,
            "band": band,
            "mode": self.modes[band],
            "deny_entries": sorted(self.entries[band]),
            "allow_entries": [],
        }

    def get_mac_auth_entries(
        self,
        mode: int | None = None,
        ssid_index: int = 0,
        *,
        band: str = "5G",
    ) -> list[str]:
        effective = self.modes[band] if mode is None else int(mode)
        if effective in {0, 1}:
            return sorted(self.entries[band])
        return []

    def set_mac_auth_mode(
        self, mode: int, ssid_index: int = 0, *, band: str = "5G"
    ) -> None:
        self.modes[band] = mode

    def prepare_mac_auth_block(
        self, mac: str, ssid_index: int = 0, *, band: str = "5G"
    ) -> dict:
        normalized = normalize_mac(mac)
        previous = self.modes[band]
        if previous == 2:
            raise RouterError("modo Allow")
        changed = previous == 0
        if changed:
            self.modes[band] = 1
        added = normalized not in self.entries[band]
        self.entries[band].add(normalized)
        return {
            "mechanism": "mac_auth",
            "mac": normalized,
            "ssid_index": ssid_index,
            "band": band,
            "previous_mode": previous,
            "changed_mode": changed,
            "added": added,
        }

    def release_mac_auth_block(
        self, mac: str, state: dict | None = None
    ) -> bool:
        return normalize_mac(mac) in self.release_mac_auth_blocks([mac], state)

    def release_mac_auth_blocks(
        self,
        macs: list[str],
        state: dict | None = None,
        *,
        restore_mode: bool = True,
    ) -> list[str]:
        state = state or {}
        band = state.get("band", "5G")
        self.remove_attempts[band] += 1
        if self.fail_remove_until[band] > 0:
            self.fail_remove_until[band] -= 1
            return []
        removed: list[str] = []
        for mac in macs:
            normalized = normalize_mac(mac)
            if normalized in self.entries[band]:
                self.entries[band].discard(normalized)
                removed.append(normalized)
        if restore_mode and state.get("changed_mode"):
            self.modes[band] = int(state.get("previous_mode", 0))
        return removed


class GhostRouter(PerBandFakeRouter):
    """Simula una MAC que reaparece justo en la verificación final."""

    def __init__(self, mac: str, ghost_call: int = 3):
        super().__init__()
        self.mac = normalize_mac(mac)
        self.ghost_call = ghost_call
        self.snapshot_calls = {"2.4G": 0, "5G": 0}

    def get_mac_auth_snapshot(
        self, ssid_index: int = 0, *, band: str = "5G"
    ) -> dict:
        snapshot = super().get_mac_auth_snapshot(ssid_index, band=band)
        self.snapshot_calls[band] += 1
        if self.snapshot_calls[band] == self.ghost_call:
            self.entries[band].add(self.mac)
            snapshot["deny_entries"] = sorted(self.entries[band])
        return snapshot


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


class MultiBandMacAuthCoordinatorTests(unittest.TestCase):
    def setUp(self):
        self.db = Database(":memory:")
        self.db.init_schema()
        self.router = PerBandFakeRouter()
        self.coordinator = MacAuthCoordinator(self.router, self.db)
        self.mac = "AA:BB:CC:DD:EE:01"

    def tearDown(self):
        self.db.close()

    def test_block_and_unblock_apply_to_both_bands(self):
        block_result = self.coordinator.reconcile([self.mac], reason="bloqueo")
        self.assertTrue(block_result["mode_changed"])
        self.assertTrue(block_result["bands"]["2.4G"]["mode_changed"])
        self.assertTrue(block_result["bands"]["5G"]["mode_changed"])
        self.assertEqual(self.router.entries["2.4G"], {self.mac})
        self.assertEqual(self.router.entries["5G"], {self.mac})
        self.assertEqual(self.router.modes, {"2.4G": 1, "5G": 1})

        result = self.coordinator.reconcile([], reason="desbloqueo")
        self.assertTrue(result["verified"])
        self.assertTrue(result["mode_changed"])
        self.assertEqual(result["mode_after"], 0)
        self.assertEqual(result["bands"]["2.4G"]["mode_after"], 0)
        self.assertEqual(result["bands"]["5G"]["mode_after"], 0)
        self.assertTrue(result["bands"]["2.4G"]["mode_changed"])
        self.assertTrue(result["bands"]["5G"]["mode_changed"])
        self.assertEqual(self.router.entries, {"2.4G": set(), "5G": set()})
        self.assertEqual(self.router.modes, {"2.4G": 0, "5G": 0})
        self.assertEqual(self.coordinator.managed_macs(), set())

    def test_unblock_retries_until_router_confirms_absence(self):
        self.coordinator.reconcile([self.mac], reason="bloqueo")
        self.router.fail_remove_until["5G"] = 2
        events: list[dict] = []

        result = self.coordinator.reconcile(
            [],
            reason="desbloqueo",
            progress=events.append,
        )

        self.assertTrue(result["verified"])
        self.assertEqual(self.router.entries["5G"], set())
        self.assertEqual(self.router.remove_attempts["5G"], 3)
        self.assertEqual(self.router.remove_attempts["2.4G"], 1)
        retries = [
            event for event in events if event.get("phase") == "reintentando"
        ]
        self.assertTrue(retries)
        percentages = [event["percent"] for event in events]
        self.assertEqual(percentages, sorted(percentages))

    def test_unblock_reports_error_after_three_failed_attempts(self):
        self.coordinator.reconcile([self.mac], reason="bloqueo")
        self.router.fail_remove_until["5G"] = 99
        events: list[dict] = []

        with self.assertRaises(MacAuthVerificationError) as caught:
            self.coordinator.reconcile(
                [],
                reason="desbloqueo",
                progress=events.append,
            )

        self.assertEqual(caught.exception.operation, "unblock")
        self.assertEqual(caught.exception.band, "5G")
        self.assertEqual(caught.exception.remaining, (self.mac,))
        self.assertEqual(self.router.remove_attempts["5G"], 3)
        self.assertIn(self.mac, self.router.entries["5G"])
        self.assertIn(self.mac, self.coordinator.managed_macs())
        self.assertEqual(self.router.entries["2.4G"], set())

    def test_legacy_flat_state_is_cleared_from_both_bands(self):
        foreign = "AA:BB:CC:DD:EE:99"
        self.db.set_state("mac_auth_managed_macs", f'["{self.mac}"]')
        self.db.set_state("mac_auth_previous_mode", "0")
        self.db.set_state("mac_auth_changed_mode", "1")
        self.router.entries["2.4G"].update({self.mac, foreign})
        self.router.entries["5G"].add(self.mac)
        self.router.modes = {"2.4G": 1, "5G": 1}

        result = self.coordinator.reconcile([], reason="desbloqueo legado")

        # La MAC gestionada se limpia en ambas bandas, pero 2.4 GHz conserva su
        # modo Deny y sus MACs ajenas porque el estado legado era solo de 5G.
        self.assertEqual(self.router.entries["2.4G"], {foreign})
        self.assertEqual(self.router.entries["5G"], set())
        self.assertEqual(self.router.modes["2.4G"], 1)
        self.assertEqual(self.router.modes["5G"], 0)
        self.assertEqual(self.coordinator.managed_macs(), set())
        self.assertTrue(result["verified"])

    def test_partial_unblock_keeps_deny_for_remaining_mac(self):
        second = "AA:BB:CC:DD:EE:02"
        self.coordinator.reconcile([self.mac, second], reason="bloqueo")
        self.router.remove_attempts = {"2.4G": 0, "5G": 0}

        result = self.coordinator.reconcile(
            [second], reason="desbloqueo parcial"
        )

        self.assertTrue(result["verified"])
        self.assertEqual(self.router.entries["2.4G"], {second})
        self.assertEqual(self.router.entries["5G"], {second})
        self.assertEqual(self.router.modes, {"2.4G": 1, "5G": 1})
        self.assertEqual(result["attempts"], 1)
        self.assertEqual(self.router.remove_attempts, {"2.4G": 1, "5G": 1})

        self.coordinator.reconcile([], reason="fin del bloqueo")
        self.assertEqual(self.router.entries, {"2.4G": set(), "5G": set()})
        self.assertEqual(self.router.modes, {"2.4G": 0, "5G": 0})

    def test_reconcile_reactivates_deny_for_remaining_mac(self):
        second = "AA:BB:CC:DD:EE:02"
        self.coordinator.reconcile([self.mac, second], reason="bloqueo")
        # Simula un reinicio del router: modo Disable pero entradas conservadas.
        self.router.modes = {"2.4G": 0, "5G": 0}

        self.coordinator.reconcile([second], reason="reparar bloqueo")

        self.assertEqual(self.router.entries["2.4G"], {second})
        self.assertEqual(self.router.entries["5G"], {second})
        self.assertEqual(self.router.modes, {"2.4G": 1, "5G": 1})

    def test_final_verification_detects_a_reappearing_mac(self):
        db = Database(":memory:")
        db.init_schema()
        router = GhostRouter(self.mac, ghost_call=3)
        router.entries["2.4G"].add(self.mac)
        router.entries["5G"].add(self.mac)
        router.modes = {"2.4G": 1, "5G": 1}
        db.set_state(
            "mac_auth_band_state",
            json.dumps(
                {
                    "2.4G": {
                        "managed": [self.mac],
                        "previous_mode": 0,
                        "changed_mode": True,
                    },
                    "5G": {
                        "managed": [self.mac],
                        "previous_mode": 0,
                        "changed_mode": True,
                    },
                }
            ),
        )
        coordinator = MacAuthCoordinator(router, db)
        events: list[dict] = []
        try:
            with self.assertRaises(MacAuthVerificationError) as caught:
                coordinator.reconcile(
                    [], reason="desbloqueo", progress=events.append
                )
            error_bands = {
                event.get("band")
                for event in events
                if event.get("phase") == "error"
                and event.get("band_state") == "error"
            }
            self.assertEqual(error_bands, {"2.4G", "5G"})
            # El error no debe dejar la banda en Disable: sigue en Deny y la
            # MAC fantasma vuelve a quedar bajo seguimiento.
            self.assertEqual(router.modes, {"2.4G": 1, "5G": 1})
            self.assertIn(self.mac, router.entries["2.4G"])
            self.assertIn(self.mac, router.entries["5G"])
            self.assertEqual(coordinator.managed_macs(), {self.mac})

            result = coordinator.reconcile([], reason="reintento")
            self.assertTrue(result["verified"])
            self.assertEqual(result["mode_after"], 0)
            self.assertEqual(router.entries, {"2.4G": set(), "5G": set()})
            self.assertEqual(router.modes, {"2.4G": 0, "5G": 0})
            self.assertEqual(coordinator.managed_macs(), set())
        finally:
            db.close()

        self.assertEqual(caught.exception.operation, "unblock")
        self.assertEqual(caught.exception.band, "2.4G")
        self.assertEqual(caught.exception.remaining, (self.mac,))
        self.assertIn("después del desbloqueo", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
