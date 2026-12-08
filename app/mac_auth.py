"""Coordinador único de la lista Deny de MAC Authentication.

La automatización del proyector y las reglas parentales comparten el mismo
mecanismo del router. Este coordinador calcula la unión de MACs que deben estar
bloqueadas en cada momento y aplica solo las diferencias, conservando el modo
previo para restaurarlo cuando ya no queda ninguna MAC gestionada por la app.
"""

from __future__ import annotations

import json
import logging
import threading
from datetime import datetime
from typing import Iterable

from .db import Database
from .router import RouterClient, RouterError
from .utils import from_iso, normalize_mac, to_iso, utc_now

LOGGER = logging.getLogger(__name__)

STATE_MANAGED = "mac_auth_managed_macs"
STATE_DESIRED = "mac_auth_desired_macs"
STATE_PREVIOUS_MODE = "mac_auth_previous_mode"
STATE_CHANGED_MODE = "mac_auth_changed_mode"
STATE_LAST_REASON = "mac_auth_last_reason"
STATE_LAST_AT = "mac_auth_last_at"


def _load_set(raw: str | None) -> set[str]:
    if not raw:
        return set()
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        return set()
    if not isinstance(value, list):
        return set()
    result: set[str] = set()
    for item in value:
        try:
            result.add(normalize_mac(str(item)))
        except ValueError:
            continue
    return result


class MacAuthCoordinator:
    def __init__(
        self,
        router: RouterClient,
        database: Database,
        *,
        ssid_index: int = 0,
    ):
        self.router = router
        self.db = database
        self.ssid_index = ssid_index
        self._lock = threading.RLock()

    def _load_state(self) -> tuple[set[str], int | None, bool]:
        managed = _load_set(self.db.get_state(STATE_MANAGED))
        previous_raw = self.db.get_state(STATE_PREVIOUS_MODE)
        previous_mode: int | None = None
        if previous_raw not in (None, ""):
            try:
                previous_mode = int(previous_raw)
            except ValueError:
                previous_mode = None
        changed_mode = self.db.get_state(STATE_CHANGED_MODE) == "1"
        return managed, previous_mode, changed_mode

    def _save_state(
        self,
        managed: set[str],
        desired: set[str],
        previous_mode: int | None,
        changed_mode: bool,
        reason: str,
        now: datetime,
    ) -> None:
        self.db.set_state(STATE_MANAGED, json.dumps(sorted(managed)))
        self.db.set_state(STATE_DESIRED, json.dumps(sorted(desired)))
        self.db.set_state(
            STATE_PREVIOUS_MODE, "" if previous_mode is None else str(previous_mode)
        )
        self.db.set_state(STATE_CHANGED_MODE, "1" if changed_mode else "0")
        self.db.set_state(STATE_LAST_REASON, reason)
        self.db.set_state(STATE_LAST_AT, to_iso(now))

    def _clear_state(self, reason: str, now: datetime) -> None:
        self._save_state(set(), set(), None, False, reason, now)

    def managed_macs(self) -> set[str]:
        managed, _, _ = self._load_state()
        return managed

    def last_desired(self) -> set[str]:
        return _load_set(self.db.get_state(STATE_DESIRED))

    def last_reconcile_at(self) -> datetime | None:
        raw = self.db.get_state(STATE_LAST_AT)
        if not raw:
            return None
        try:
            return from_iso(raw)
        except ValueError:
            return None

    def reconcile(
        self,
        desired_macs: Iterable[str],
        *,
        reason: str = "",
        now: datetime | None = None,
    ) -> dict:
        with self._lock:
            return self._reconcile(desired_macs, reason=reason, now=now)

    def _reconcile(
        self,
        desired_macs: Iterable[str],
        *,
        reason: str = "",
        now: datetime | None = None,
    ) -> dict:
        moment = now or utc_now()
        desired: set[str] = set()
        for mac in desired_macs:
            if not mac:
                continue
            try:
                desired.add(normalize_mac(mac))
            except ValueError:
                LOGGER.warning("MAC inválida ignorada en reconciliación: %r", mac)

        snapshot = self.router.get_mac_auth_snapshot(self.ssid_index)
        mode = int(snapshot.get("mode", 0))
        entries = {normalize_mac(mac) for mac in snapshot.get("deny_entries", [])}
        managed, previous_mode, changed_mode = self._load_state()
        result = {
            "desired": sorted(desired),
            "managed_before": sorted(managed),
            "mode_before": mode,
            "added": [],
            "removed": [],
            "mode_changed": False,
        }

        if mode == 2:
            raise RouterError(
                "MAC Authentication está en modo Allow. La aplicación no "
                "puede gestionar bloqueos sin invertir la política de acceso."
            )

        if not desired:
            for mac in sorted(managed & entries):
                removed = self.router.release_mac_auth_block(
                    mac,
                    {
                        "previous_mode": 1,
                        "changed_mode": False,
                        "ssid_index": self.ssid_index,
                    },
                )
                if removed:
                    result["removed"].append(mac)
            managed.clear()
            if changed_mode and previous_mode is not None and previous_mode != 1:
                self.router.set_mac_auth_mode(previous_mode, self.ssid_index)
                result["mode_changed"] = True
            self._clear_state(reason or "sin bloqueos", moment)
            result["mode_after"] = (
                previous_mode
                if changed_mode and previous_mode is not None
                else mode
            )
            LOGGER.info(
                "MAC Authentication sin bloqueos gestionados; modo final %s.",
                result["mode_after"],
            )
            return result

        if mode == 0:
            disabled_entries = {
                normalize_mac(mac)
                for mac in self.router.get_mac_auth_entries(0, self.ssid_index)
            }
            if disabled_entries and not disabled_entries.issubset(managed):
                raise RouterError(
                    "MAC Authentication tiene MACs guardadas en la lista "
                    "deshabilitada. Activar Deny automáticamente podría bloquear "
                    "esos equipos. Revisa y vacía esa lista manualmente."
                )
            if previous_mode is None:
                previous_mode = 0
                changed_mode = True
            self.router.set_mac_auth_mode(1, self.ssid_index)
            result["mode_changed"] = True
            entries = {
                normalize_mac(mac)
                for mac in self.router.get_mac_auth_entries(1, self.ssid_index)
            }
        elif mode == 1:
            if previous_mode is None:
                previous_mode = 1
                changed_mode = False
        else:
            raise RouterError(f"Modo de MAC Authentication desconocido: {mode}.")

        # Guarda el modo previo antes de tocar entradas: si el router falla a
        # mitad de la operación, el siguiente intento aún sabe cómo revertir.
        self._save_state(
            managed, desired, previous_mode, changed_mode, reason, moment
        )
        try:
            for mac in sorted(desired):
                if mac in entries:
                    continue
                state = self.router.prepare_mac_auth_block(mac, self.ssid_index)
                if state.get("added"):
                    managed.add(mac)
                result["added"].append(mac)

            for mac in sorted(managed - desired):
                removed = self.router.release_mac_auth_block(
                    mac,
                    {
                        "previous_mode": 1,
                        "changed_mode": False,
                        "ssid_index": self.ssid_index,
                    },
                )
                if removed:
                    result["removed"].append(mac)
                managed.discard(mac)
        finally:
            self._save_state(
                managed, desired, previous_mode, changed_mode, reason, moment
            )

        final_snapshot = self.router.get_mac_auth_snapshot(self.ssid_index)
        final_mode = int(final_snapshot.get("mode", 0))
        final_entries = {
            normalize_mac(mac) for mac in final_snapshot.get("deny_entries", [])
        }
        missing = desired - final_entries
        if missing:
            raise RouterError(
                "El router no confirmó las MACs en la lista Deny: "
                + ", ".join(sorted(missing))
            )
        if final_mode != 1:
            raise RouterError(
                f"El router no mantuvo MAC Authentication en modo Deny (modo {final_mode})."
            )

        self._save_state(
            managed,
            desired,
            previous_mode,
            changed_mode,
            reason or "reconciliación",
            moment,
        )
        result.update(
            {
                "mode_after": final_mode,
                "managed_after": sorted(managed),
                "deny_after": sorted(final_entries),
            }
        )
        LOGGER.info(
            "MAC Authentication reconciliado: deseadas=%s añadidas=%s "
            "quitadas=%s modo=%s.",
            sorted(desired),
            result["added"],
            result["removed"],
            final_mode,
        )
        return result
