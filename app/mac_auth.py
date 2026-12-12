"""Coordinador único de las listas Deny de MAC Authentication.

El router expone una página independiente para 2.4 GHz y otra para 5 GHz. Este
coordinador calcula la unión de MACs que deben estar bloqueadas en cada momento,
la aplica en ambas bandas y verifica el resultado leyendo cada lista Deny. En un
desbloqueo, la MAC se elimina de las dos bandas y se comprueba su ausencia; si el
router no la confirma, se reintenta hasta tres veces antes de reportar el error.
"""

from __future__ import annotations

import json
import logging
import threading
from datetime import datetime
from typing import Any, Callable, Iterable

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
STATE_BANDS = "mac_auth_band_state"

BANDS = ("2.4G", "5G")
BAND_LABELS = {"2.4G": "2.4 GHz", "5G": "5 GHz"}
MAX_ATTEMPTS = 3
BAND_PROGRESS = {"2.4G": (8, 40), "5G": (42, 76)}

ProgressCallback = Callable[[dict[str, Any]], None]


class MacAuthVerificationError(RouterError):
    """El router no confirmó el cambio después de todos los reintentos."""

    def __init__(
        self,
        message: str,
        *,
        band: str | None = None,
        remaining: Iterable[str] = (),
        attempts: int = MAX_ATTEMPTS,
        operation: str = "verify",
    ):
        super().__init__(message)
        self.band = band
        self.remaining = tuple(sorted(remaining))
        self.attempts = attempts
        self.operation = operation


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


def _normalize_mac_set(items: Any) -> set[str]:
    result: set[str] = set()
    if not isinstance(items, (list, tuple, set)):
        return result
    for item in items:
        try:
            result.add(normalize_mac(str(item)))
        except ValueError:
            continue
    return result


def _empty_band_state() -> dict[str, Any]:
    return {
        "managed": set(),
        "previous_mode": None,
        "changed_mode": False,
    }


def _previous_mode(value: Any) -> int | None:
    if value in (None, ""):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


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

    # ------------------------------------------------------------------
    # Estado por banda
    # ------------------------------------------------------------------
    def _load_band_state(self) -> dict[str, dict[str, Any]]:
        raw = self.db.get_state(STATE_BANDS)
        if raw:
            try:
                payload = json.loads(raw)
            except (TypeError, ValueError):
                payload = None
            if isinstance(payload, dict):
                result: dict[str, dict[str, Any]] = {}
                for band in BANDS:
                    item = payload.get(band)
                    state = _empty_band_state()
                    if isinstance(item, dict):
                        state["managed"] = _normalize_mac_set(
                            item.get("managed")
                        )
                        state["previous_mode"] = _previous_mode(
                            item.get("previous_mode")
                        )
                        state["changed_mode"] = bool(
                            item.get("changed_mode")
                        )
                    result[band] = state
                return result

        # Migración desde el estado plano anterior (solo 5G). Las MACs se
        # asignan a ambas bandas para limpiar posibles huérfanas, pero el modo
        # previo solo pertenece a 5G: 2.4 GHz nunca fue gestionada por el código
        # anterior y no se debe cambiar su modo por herencia.
        legacy_managed = _load_set(self.db.get_state(STATE_MANAGED))
        previous = _previous_mode(self.db.get_state(STATE_PREVIOUS_MODE))
        changed = self.db.get_state(STATE_CHANGED_MODE) == "1"
        return {
            band: {
                "managed": set(legacy_managed),
                "previous_mode": previous if band == "5G" else None,
                "changed_mode": changed if band == "5G" else False,
            }
            for band in BANDS
        }

    def _save_band_state(
        self,
        bands: dict[str, dict[str, Any]],
        desired: set[str],
        reason: str,
        now: datetime,
    ) -> None:
        payload: dict[str, Any] = {}
        managed_union: set[str] = set()
        for band in BANDS:
            state = bands[band]
            managed_union.update(state["managed"])
            payload[band] = {
                "managed": sorted(state["managed"]),
                "previous_mode": state["previous_mode"],
                "changed_mode": bool(state["changed_mode"]),
            }
        self.db.set_state(STATE_BANDS, json.dumps(payload, ensure_ascii=False))
        # Se conservan las claves planas por compatibilidad con diagnósticos y
        # versiones anteriores.
        self.db.set_state(STATE_MANAGED, json.dumps(sorted(managed_union)))
        reference = bands["5G"]
        self.db.set_state(
            STATE_PREVIOUS_MODE,
            ""
            if reference["previous_mode"] is None
            else str(reference["previous_mode"]),
        )
        self.db.set_state(
            STATE_CHANGED_MODE, "1" if reference["changed_mode"] else "0"
        )
        self.db.set_state(STATE_DESIRED, json.dumps(sorted(desired)))
        self.db.set_state(STATE_LAST_REASON, reason)
        self.db.set_state(STATE_LAST_AT, to_iso(now))

    def _clear_state(self, reason: str, now: datetime) -> None:
        cleared = {band: _empty_band_state() for band in BANDS}
        self._save_band_state(cleared, set(), reason, now)

    def managed_macs(self) -> set[str]:
        managed: set[str] = set()
        for state in self._load_band_state().values():
            managed.update(state["managed"])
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

    # ------------------------------------------------------------------
    # Progreso
    # ------------------------------------------------------------------
    @staticmethod
    def _notify(
        progress: ProgressCallback | None,
        percent: int,
        message: str,
        **extra: Any,
    ) -> None:
        if progress is None:
            return
        payload = {
            "percent": max(0, min(100, int(percent))),
            "message": message,
        }
        payload.update(extra)
        try:
            progress(payload)
        except Exception:
            LOGGER.exception("El callback de progreso del desbloqueo falló.")

    # ------------------------------------------------------------------
    # Reconciliación
    # ------------------------------------------------------------------
    def reconcile(
        self,
        desired_macs: Iterable[str],
        *,
        reason: str = "",
        now: datetime | None = None,
        progress: ProgressCallback | None = None,
    ) -> dict:
        with self._lock:
            return self._reconcile(
                desired_macs,
                reason=reason,
                now=now,
                progress=progress,
            )

    def _reconcile(
        self,
        desired_macs: Iterable[str],
        *,
        reason: str = "",
        now: datetime | None = None,
        progress: ProgressCallback | None = None,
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

        bands = self._load_band_state()
        managed_before_by_band = {
            band: set(bands[band]["managed"]) for band in BANDS
        }
        managed_before = set().union(*managed_before_by_band.values())
        result: dict[str, Any] = {
            "desired": sorted(desired),
            "managed_before": sorted(managed_before),
            "bands": {},
            "added": [],
            "removed": [],
            "verified": False,
            "attempts": 0,
        }

        self._notify(
            progress,
            7,
            "Preparando la verificación de MAC Authentication…",
            phase="preparando",
        )

        for band in BANDS:
            label = BAND_LABELS[band]
            start, end = BAND_PROGRESS[band]
            self._notify(
                progress,
                start,
                f"Consultando MAC Authentication en {label}…",
                phase="consultando",
                band=band,
                band_state="working",
            )
            try:
                band_result = self._reconcile_band(
                    band,
                    bands[band],
                    desired,
                    progress=progress,
                    percent_start=start,
                    percent_end=end,
                )
            finally:
                # Guarda el avance aunque una banda falle a mitad de camino.
                self._save_band_state(
                    bands, desired, reason or "reconciliación", moment
                )
            result["bands"][band] = band_result
            result["added"].extend(band_result["added"])
            result["removed"].extend(band_result["removed"])
            result["attempts"] = max(
                result["attempts"], int(band_result.get("attempts", 0))
            )

        # Segunda verificación global: vuelve a leer ambas listas antes de
        # confirmar el resultado a la capa de negocio.
        self._notify(
            progress,
            82,
            "Verificación final en 2.4 GHz y 5 GHz…",
            phase="verificando",
            band_state="final",
        )
        final_errors: list[MacAuthVerificationError] = []
        for band in BANDS:
            label = BAND_LABELS[band]
            snapshot = self.router.get_mac_auth_snapshot(
                self.ssid_index, band=band
            )
            mode = int(snapshot.get("mode", 0))
            entries = {
                normalize_mac(mac)
                for mac in snapshot.get("deny_entries", [])
            }
            should_be_absent = managed_before_by_band[band] - desired
            leftovers = should_be_absent & entries
            if leftovers:
                # La MAC reapareció: vuelve a quedar bajo seguimiento para que
                # el próximo chequeo pueda reintentar el desbloqueo.
                bands[band]["managed"].update(leftovers)
                final_errors.append(
                    MacAuthVerificationError(
                        f"El router aún muestra MACs que debían quedar fuera de "
                        f"la lista Deny en {label} después del desbloqueo: "
                        f"{', '.join(sorted(leftovers))}.",
                        band=band,
                        remaining=leftovers,
                        attempts=MAX_ATTEMPTS,
                        operation="unblock",
                    )
                )
                self._notify(
                    progress,
                    88,
                    f"El router aún muestra {', '.join(sorted(leftovers))} en "
                    f"{label}; el desbloqueo no se confirmó.",
                    phase="error",
                    band=band,
                    band_state="error",
                    attempt=MAX_ATTEMPTS,
                    total_attempts=MAX_ATTEMPTS,
                )
                continue
            if desired:
                missing = desired - entries
                if missing or mode != 1:
                    reason_text = (
                        ", ".join(sorted(missing))
                        if missing
                        else f"modo {mode} (se esperaba Deny)"
                    )
                    final_errors.append(
                        MacAuthVerificationError(
                            f"El router no confirmó el bloqueo en {label}: "
                            f"{reason_text}.",
                            band=band,
                            remaining=missing,
                            attempts=MAX_ATTEMPTS,
                            operation="block",
                        )
                    )
                    self._notify(
                        progress,
                        88,
                        f"El router no confirmó el bloqueo en {label}: "
                        f"{reason_text}.",
                        phase="error",
                        band=band,
                        band_state="error",
                        attempt=MAX_ATTEMPTS,
                        total_attempts=MAX_ATTEMPTS,
                    )
                    continue
            result["bands"][band]["mode_after"] = mode
            result["bands"][band]["deny_after"] = sorted(entries)
            result["bands"][band]["verified"] = True
            self._notify(
                progress,
                84 if band == "2.4G" else 86,
                f"Desbloqueo confirmado en {label}."
                if not desired
                else f"Bloqueo confirmado en {label}.",
                phase="verificado",
                band=band,
                band_state="verified",
            )

        if final_errors:
            self._save_band_state(
                bands, desired, reason or "reconciliación", moment
            )
            raise final_errors[0]

        if not desired:
            # La restauración del modo se hace solo después de la verificación
            # final: si una MAC reaparece, la banda debe seguir en Deny.
            for band in BANDS:
                restored_mode = self._restore_previous_mode(
                    band,
                    bands[band],
                    progress=progress,
                    percent=88,
                )
                if restored_mode is not None:
                    result["bands"][band]["mode_after"] = restored_mode
            bands = {band: _empty_band_state() for band in BANDS}
            self._clear_state(reason or "sin bloqueos", moment)
        else:
            self._save_band_state(
                bands,
                desired,
                reason or "reconciliación",
                moment,
            )

        reference = result["bands"]["5G"]
        for band in BANDS:
            item = result["bands"][band]
            item["mode_changed"] = item.get("mode_before") != item.get(
                "mode_after"
            )
        result.update(
            {
                "mode_before": result["bands"]["2.4G"]["mode_before"],
                "mode_after": reference.get("mode_after", 0),
                "mode_changed": any(
                    item.get("mode_before") != item.get("mode_after")
                    for item in result["bands"].values()
                ),
                "managed_after": sorted(
                    set().union(
                        *(state["managed"] for state in bands.values())
                    )
                ),
                "deny_after": reference.get("deny_after", []),
                "deny_after_by_band": {
                    band: result["bands"][band].get("deny_after", [])
                    for band in BANDS
                },
                "verified": True,
            }
        )
        self._notify(
            progress,
            90,
            "Desbloqueo verificado en 2.4 GHz y 5 GHz."
            if not desired
            else "Bloqueo verificado en 2.4 GHz y 5 GHz.",
            phase="completado",
            band_state="verified",
        )
        LOGGER.info(
            "MAC Authentication reconciliado en ambas bandas: deseadas=%s "
            "añadidas=%s quitadas=%s.",
            sorted(desired),
            result["added"],
            result["removed"],
        )
        return result

    def _reconcile_band(
        self,
        band: str,
        state: dict[str, Any],
        desired: set[str],
        *,
        progress: ProgressCallback | None,
        percent_start: int,
        percent_end: int,
    ) -> dict[str, Any]:
        label = BAND_LABELS[band]
        snapshot = self.router.get_mac_auth_snapshot(
            self.ssid_index, band=band
        )
        mode = int(snapshot.get("mode", 0))
        entries = {
            normalize_mac(mac) for mac in snapshot.get("deny_entries", [])
        }
        band_result: dict[str, Any] = {
            "mode_before": mode,
            "mode_after": mode,
            "mode_changed": False,
            "added": [],
            "removed": [],
            "attempts": 0,
            "verified": False,
        }

        if mode == 2:
            raise RouterError(
                f"MAC Authentication de {label} está en modo Allow. La "
                "aplicación no puede gestionar bloqueos sin invertir la "
                "política de acceso."
            )

        if desired:
            mode, entries = self._ensure_deny_mode(
                band,
                state,
                mode,
                entries,
                progress=progress,
                percent=percent_start + 2,
            )
            if mode != band_result["mode_before"]:
                band_result["mode_changed"] = True

            for mac in sorted(desired - entries):
                self._notify(
                    progress,
                    percent_start + 4,
                    f"Bloqueando {mac} en {label}…",
                    phase="bloqueando",
                    band=band,
                    band_state="working",
                )
                try:
                    prepared = self.router.prepare_mac_auth_block(
                        mac, self.ssid_index, band=band
                    )
                except RouterError as exc:
                    raise RouterError(f"{label}: {exc}") from exc
                if prepared.get("added"):
                    state["managed"].add(mac)
                band_result["added"].append(mac)

            remove_targets = state["managed"] - desired
        else:
            remove_targets = set(state["managed"])

        if remove_targets:
            self._release_targets(
                band,
                state,
                remove_targets,
                band_result,
                progress=progress,
                percent_start=percent_start,
                percent_end=percent_end,
                restore_mode=False,
            )

        if desired:
            self._verify_presence(
                band,
                state,
                desired,
                band_result,
                progress=progress,
                percent_start=percent_start,
                percent_end=percent_end,
            )
        else:
            band_result["verified"] = True

        return band_result

    def _ensure_deny_mode(
        self,
        band: str,
        state: dict[str, Any],
        mode: int,
        entries: set[str],
        *,
        progress: ProgressCallback | None,
        percent: int,
    ) -> tuple[int, set[str]]:
        label = BAND_LABELS[band]
        if mode == 0:
            disabled_entries = {
                normalize_mac(mac)
                for mac in self.router.get_mac_auth_entries(
                    0, self.ssid_index, band=band
                )
            }
            if disabled_entries and not disabled_entries.issubset(
                state["managed"]
            ):
                raise RouterError(
                    f"MAC Authentication de {label} tiene MACs guardadas en la "
                    "lista deshabilitada. Activar Deny automáticamente podría "
                    "bloquear esos equipos. Revisa y vacía esa lista manualmente."
                )
            if state["previous_mode"] is None:
                state["previous_mode"] = 0
                state["changed_mode"] = True
            self._notify(
                progress,
                percent,
                f"Activando modo Deny en {label}…",
                phase="preparando",
                band=band,
                band_state="working",
            )
            self.router.set_mac_auth_mode(1, self.ssid_index, band=band)
            return 1, {
                normalize_mac(mac)
                for mac in self.router.get_mac_auth_entries(
                    1, self.ssid_index, band=band
                )
            }
        if mode == 1:
            if state["previous_mode"] is None:
                state["previous_mode"] = 1
                state["changed_mode"] = False
            return 1, entries
        raise RouterError(f"Modo de MAC Authentication desconocido: {mode}.")

    def _release_targets(
        self,
        band: str,
        state: dict[str, Any],
        targets: set[str],
        band_result: dict[str, Any],
        *,
        progress: ProgressCallback | None,
        percent_start: int,
        percent_end: int,
        restore_mode: bool,
    ) -> None:
        label = BAND_LABELS[band]
        remaining = set(targets)
        previous_mode = state["previous_mode"]
        if previous_mode is None:
            previous_mode = 1
        span = max(1, percent_end - percent_start)
        for attempt in range(1, MAX_ATTEMPTS + 1):
            base = percent_start + int(span * (attempt - 1) / MAX_ATTEMPTS)
            self._notify(
                progress,
                base + 1,
                f"Quitando {', '.join(sorted(remaining))} de {label} "
                f"(intento {attempt} de {MAX_ATTEMPTS})…",
                phase="desbloqueando",
                band=band,
                band_state="working",
                attempt=attempt,
                total_attempts=MAX_ATTEMPTS,
            )
            try:
                self.router.release_mac_auth_blocks(
                    sorted(remaining),
                    {
                        "previous_mode": previous_mode,
                        "changed_mode": bool(state["changed_mode"]),
                        "ssid_index": self.ssid_index,
                        "band": band,
                    },
                    restore_mode=restore_mode,
                )
            except RouterError as exc:
                LOGGER.warning(
                    "No se pudieron quitar MACs de %s (intento %s): %s",
                    label,
                    attempt,
                    exc,
                )

            self._notify(
                progress,
                base + 4,
                f"Verificando que {', '.join(sorted(remaining))} ya no esté "
                f"en {label}…",
                phase="verificando",
                band=band,
                band_state="verifying",
                attempt=attempt,
                total_attempts=MAX_ATTEMPTS,
            )
            snapshot = self.router.get_mac_auth_snapshot(
                self.ssid_index, band=band
            )
            present = {
                normalize_mac(mac)
                for mac in snapshot.get("deny_entries", [])
            }
            still = remaining & present
            band_result["attempts"] = max(
                int(band_result.get("attempts", 0)), attempt
            )
            if not still:
                state["managed"] -= targets
                band_result["removed"] = sorted(
                    set(band_result.get("removed", [])) | targets
                )
                self._notify(
                    progress,
                    min(percent_end, base + 7),
                    f"Desbloqueo confirmado en {label}.",
                    phase="verificado",
                    band=band,
                    band_state="verified",
                )
                return
            remaining = still
            if attempt < MAX_ATTEMPTS:
                self._notify(
                    progress,
                    base + 6,
                    f"El router aún muestra {', '.join(sorted(remaining))} en "
                    f"{label}. Reintento {attempt + 1} de {MAX_ATTEMPTS}…",
                    phase="reintentando",
                    band=band,
                    band_state="retrying",
                    attempt=attempt + 1,
                    total_attempts=MAX_ATTEMPTS,
                )

        raise MacAuthVerificationError(
            f"El router no confirmó el desbloqueo en {label} después de "
            f"{MAX_ATTEMPTS} intentos. MAC(s) restante(s): "
            f"{', '.join(sorted(remaining))}.",
            band=band,
            remaining=remaining,
            attempts=MAX_ATTEMPTS,
            operation="unblock",
        )

    def _verify_presence(
        self,
        band: str,
        state: dict[str, Any],
        desired: set[str],
        band_result: dict[str, Any],
        *,
        progress: ProgressCallback | None,
        percent_start: int,
        percent_end: int,
    ) -> None:
        label = BAND_LABELS[band]
        span = max(1, percent_end - percent_start)
        missing = set(desired)
        last_mode = 0
        for attempt in range(1, MAX_ATTEMPTS + 1):
            base = percent_start + int(span * (attempt - 1) / MAX_ATTEMPTS)
            self._notify(
                progress,
                base + 2,
                f"Verificando bloqueo en {label} (intento {attempt} de "
                f"{MAX_ATTEMPTS})…",
                phase="verificando",
                band=band,
                band_state="verifying",
                attempt=attempt,
                total_attempts=MAX_ATTEMPTS,
            )
            snapshot = self.router.get_mac_auth_snapshot(
                self.ssid_index, band=band
            )
            mode = int(snapshot.get("mode", 0))
            last_mode = mode
            entries = {
                normalize_mac(mac)
                for mac in snapshot.get("deny_entries", [])
            }
            missing = desired - entries
            band_result["attempts"] = max(
                int(band_result.get("attempts", 0)), attempt
            )
            if not missing and mode == 1:
                band_result.update(
                    {
                        "mode_after": mode,
                        "deny_after": sorted(entries),
                        "verified": True,
                    }
                )
                self._notify(
                    progress,
                    min(percent_end, base + 6),
                    f"Bloqueo confirmado en {label}.",
                    phase="verificado",
                    band=band,
                    band_state="verified",
                )
                return
            if attempt < MAX_ATTEMPTS:
                self._notify(
                    progress,
                    base + 4,
                    f"El router no confirmó todas las MACs en {label}. "
                    f"Reintento {attempt + 1} de {MAX_ATTEMPTS}…",
                    phase="reintentando",
                    band=band,
                    band_state="retrying",
                    attempt=attempt + 1,
                    total_attempts=MAX_ATTEMPTS,
                )
                try:
                    mode, entries = self._ensure_deny_mode(
                        band,
                        state,
                        mode,
                        entries,
                        progress=progress,
                        percent=base + 4,
                    )
                    for mac in sorted(missing):
                        prepared = self.router.prepare_mac_auth_block(
                            mac, self.ssid_index, band=band
                        )
                        if prepared.get("added"):
                            state["managed"].add(mac)
                except RouterError as exc:
                    LOGGER.warning(
                        "Reintento de bloqueo en %s falló: %s", label, exc
                    )

        if missing:
            reason_text = (
                f"MAC(s) faltante(s): {', '.join(sorted(missing))} "
                f"(modo {last_mode})."
            )
        else:
            reason_text = f"modo {last_mode} (se esperaba Deny)."
        raise MacAuthVerificationError(
            f"El router no confirmó el bloqueo en {label} después de "
            f"{MAX_ATTEMPTS} intentos. {reason_text}",
            band=band,
            remaining=missing,
            attempts=MAX_ATTEMPTS,
            operation="block",
        )

    def _restore_previous_mode(
        self,
        band: str,
        state: dict[str, Any],
        *,
        progress: ProgressCallback | None,
        percent: int,
    ) -> int | None:
        if not state["changed_mode"] or state["previous_mode"] is None:
            return None
        if state["managed"]:
            return None
        label = BAND_LABELS[band]
        snapshot = self.router.get_mac_auth_snapshot(
            self.ssid_index, band=band
        )
        previous_mode = int(state["previous_mode"])
        if int(snapshot.get("mode", 0)) != previous_mode:
            self._notify(
                progress,
                percent,
                f"Restaurando el modo de MAC Authentication en {label}…",
                phase="restaurando",
                band=band,
                band_state="working",
            )
            self.router.set_mac_auth_mode(
                previous_mode, self.ssid_index, band=band
            )
        state["changed_mode"] = False
        state["previous_mode"] = None
        return previous_mode
