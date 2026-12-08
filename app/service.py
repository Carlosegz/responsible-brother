"""Lógica de negocio: detección de dispositivos, bloqueo, desbloqueo y auditoría."""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import datetime, time, timedelta, timezone
from typing import Any, Callable, Optional

from .actors import ActorContext
from .config import AppConfig
from .db import Database
from .router import RouterClient, RouterError
from .utils import ensure_utc, from_iso, to_iso, utc_now

LOGGER = logging.getLogger(__name__)


@dataclass
class CheckResult:
    checked_at: datetime
    both_connected: bool
    devices: dict[str, dict[str, Any]]
    action: str
    message: str
    block_id: Optional[int] = None
    error: Optional[str] = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "checked_at": to_iso(self.checked_at),
            "both_connected": self.both_connected,
            "devices": self.devices,
            "action": self.action,
            "message": self.message,
            "block_id": self.block_id,
            "error": self.error,
        }


class AutomationService:
    def __init__(
        self,
        config: AppConfig,
        database: Database,
        router: RouterClient,
        now_fn: Callable[[], datetime] | None = None,
    ):
        self.config = config
        self.db = database
        self.router = router
        self._now_fn = now_fn or utc_now

    # ------------------------------------------------------------------
    # Utilidades de fecha
    # ------------------------------------------------------------------
    def now_utc(self) -> datetime:
        return ensure_utc(self._now_fn())

    def local_now(self, now: datetime | None = None) -> datetime:
        return ensure_utc(now or self.now_utc()).astimezone(self.config.timezone)

    def format_local(self, value: str | datetime | None) -> str | None:
        if value is None:
            return None
        moment = from_iso(value) if isinstance(value, str) else ensure_utc(value)
        return moment.astimezone(self.config.timezone).strftime("%Y-%m-%d %H:%M:%S")

    def next_local_midnight(self, now: datetime) -> datetime:
        local = self.local_now(now)
        tomorrow = local.date() + timedelta(days=1)
        return datetime.combine(tomorrow, time.min, tzinfo=self.config.timezone).astimezone(
            timezone.utc
        )

    @staticmethod
    def _validate_manual_duration(
        duration_minutes: int | None, until_end_of_day: bool
    ) -> None:
        if duration_minutes is not None and until_end_of_day:
            raise ValueError(
                "Elige una sola opción de duración: minutos o resto del día."
            )
        if duration_minutes is not None:
            if isinstance(duration_minutes, bool) or not isinstance(
                duration_minutes, int
            ):
                raise ValueError("Los minutos deben ser un número entero.")
            if duration_minutes < 1 or duration_minutes > 1440:
                raise ValueError("Los minutos deben estar entre 1 y 1440.")

    # ------------------------------------------------------------------
    # Estado / errores
    # ------------------------------------------------------------------
    def _set_last_check(self, result: CheckResult) -> None:
        self.db.set_state("last_check_at", to_iso(result.checked_at))
        self.db.set_state(
            "last_check", json.dumps(result.to_dict(), ensure_ascii=False)
        )
        if result.error:
            self.db.set_state(
                "last_error",
                json.dumps(
                    {"message": result.error, "at": to_iso(result.checked_at)},
                    ensure_ascii=False,
                ),
            )
        else:
            self.db.set_state("last_error", "")

    def _set_error(self, message: str, now: datetime | None = None) -> None:
        self.db.set_state(
            "last_error",
            json.dumps(
                {"message": message, "at": to_iso(now or self.now_utc())},
                ensure_ascii=False,
            ),
        )
        LOGGER.error(message)

    def _block_router_state(self, block: dict[str, Any]) -> dict[str, Any]:
        raw = block.get("router_state")
        if raw:
            try:
                parsed = json.loads(raw)
                if isinstance(parsed, dict):
                    return parsed
            except json.JSONDecodeError:
                LOGGER.warning("router_state inválido en bloque %s", block.get("id"))
        return {
            "mechanism": "mac_auth",
            "mac": block.get("mac"),
            "ssid_index": self.config.mac_auth_ssid_index,
            "previous_mode": 0,
            "changed_mode": True,
            "added": True,
        }

    # ------------------------------------------------------------------
    # Inspección de dispositivos
    # ------------------------------------------------------------------
    def _build_device_states(
        self, clients: list[Any]
    ) -> tuple[dict[str, dict[str, Any]], bool]:
        by_mac: dict[str, Any] = {}
        for client in clients:
            if not client.associated:
                continue
            # Si el mismo equipo aparece en ambas bandas, priorizamos 5G.
            current = by_mac.get(client.mac)
            if current is None or (current.band != "5G" and client.band == "5G"):
                by_mac[client.mac] = client

        states: dict[str, dict[str, Any]] = {}
        for key, device in self.config.devices.items():
            client = by_mac.get(device.mac_normalized)
            states[key] = {
                "key": key,
                "name": device.name,
                "mac": device.mac_normalized,
                "connected": bool(client),
                "ip": client.ip if client else None,
                "band": client.band if client else None,
            }
        both_connected = all(
            states[key]["connected"] for key in self.config.monitored_devices
        )
        return states, both_connected

    def get_connected_devices(self) -> tuple[dict[str, dict[str, Any]], bool]:
        clients = self.router.get_clients()
        return self._build_device_states(clients)

    # ------------------------------------------------------------------
    # Expiración de bloques (2 horas)
    # ------------------------------------------------------------------
    def process_expirations(
        self, now: datetime | None = None, dry_run: bool = False
    ) -> list[dict[str, Any]]:
        moment = ensure_utc(now or self.now_utc())
        active = self.db.get_active_block()
        if not active:
            return []
        planned_end = from_iso(active["planned_end_at"])
        if moment < planned_end:
            return []

        if dry_run:
            return [
                {
                    "block_id": active["id"],
                    "mac": active["mac"],
                    "would_unblock": True,
                    "planned_end_at": active["planned_end_at"],
                }
            ]

        try:
            state = self._block_router_state(active)
            removed = self.router.release_mac_auth_block(active["mac"], state)
            if not removed:
                LOGGER.warning(
                    "La MAC %s ya no estaba en la lista Deny del router; "
                    "se cierra el bloqueo en BD.",
                    active["mac"],
                )
        except RouterError as exc:
            self._set_error(
                f"No se pudo levantar automáticamente el bloqueo {active['id']}: {exc}",
                moment,
            )
            raise

        self.db.end_block(
            int(active["id"]),
            ended_at=moment,
            reason="auto_expiry",
            details="Bloqueo de duración configurada finalizado.",
        )
        self.db.add_event(
            event_type="unblock",
            block_id=int(active["id"]),
            mac=active["mac"],
            device_name=active.get("device_name"),
            trigger="auto_expiry",
            actor_name="sistema",
            source="scheduler",
            message=(
                f"Bloqueo automático finalizado tras "
                f"{self.config.block_duration_hours:g} horas."
            ),
            created_at=moment,
        )
        self.db.set_state(
            "last_expiration",
            json.dumps(
                {
                    "block_id": active["id"],
                    "at": to_iso(moment),
                    "mac": active["mac"],
                },
                ensure_ascii=False,
            ),
        )
        # Evita re-bloquear de inmediato: deja libre al menos un intervalo de chequeo.
        self.db.set_state(
            "autoblock_cooldown_until",
            to_iso(moment + timedelta(seconds=self.config.check_interval_seconds)),
        )
        LOGGER.info("Bloqueo %s expirado y levantado.", active["id"])
        return [
            {
                "block_id": active["id"],
                "mac": active["mac"],
                "unblocked": True,
                "at": to_iso(moment),
            }
        ]

    # ------------------------------------------------------------------
    # Ciclo de verificación
    # ------------------------------------------------------------------
    def check_cycle(
        self, now: datetime | None = None, dry_run: bool | None = None
    ) -> dict[str, Any]:
        moment = ensure_utc(now or self.now_utc())
        if not self.config.automation_enabled:
            result = CheckResult(
                checked_at=moment,
                both_connected=False,
                devices={},
                action="disabled",
                message="La automatización está deshabilitada en config.yaml.",
            )
            self._set_last_check(result)
            return result.to_dict()

        use_dry_run = (
            self.config.automation_dry_run if dry_run is None else bool(dry_run)
        )

        just_unblocked = False
        try:
            expired = self.process_expirations(moment, dry_run=use_dry_run)
            just_unblocked = bool(expired) and not use_dry_run
        except RouterError as exc:
            result = CheckResult(
                checked_at=moment,
                both_connected=False,
                devices={},
                action="error",
                message="No se pudo procesar la expiración del bloqueo.",
                error=str(exc),
            )
            self._set_last_check(result)
            return result.to_dict()

        active = self.db.get_active_block()
        suppression = self.db.get_active_suppression(moment)

        try:
            clients = self.router.get_clients()
        except RouterError as exc:
            result = CheckResult(
                checked_at=moment,
                both_connected=False,
                devices={},
                action="error",
                message="No se pudo consultar el estado de los dispositivos.",
                error=str(exc),
            )
            self._set_last_check(result)
            return result.to_dict()

        devices, both_connected = self._build_device_states(clients)

        if just_unblocked:
            result = CheckResult(
                checked_at=moment,
                both_connected=both_connected,
                devices=devices,
                action="just_unblocked",
                message=(
                    "Se levantó el bloqueo de duración configurada. "
                    "No se vuelve a bloquear en este mismo ciclo."
                ),
            )
            self._set_last_check(result)
            return result.to_dict()

        if active:
            message = "Ya existe un bloqueo activo; se espera su expiración."
            error = None
            try:
                snapshot = self.router.get_mac_auth_snapshot(
                    self.config.mac_auth_ssid_index
                )
                if (
                    snapshot.get("mode") != 1
                    or active["mac"] not in snapshot.get("deny_entries", [])
                ):
                    LOGGER.warning(
                        "El bloqueo %s no estaba aplicado en MAC Authentication; "
                        "se reaplica.",
                        active["id"],
                    )
                    self.router.prepare_mac_auth_block(
                        active["mac"],
                        ssid_index=self.config.mac_auth_ssid_index,
                    )
                    message = (
                        "Bloqueo activo reaplicado en MAC Authentication; "
                        "se espera su expiración."
                    )
            except RouterError as exc:
                error = f"No se pudo verificar/reaplicar el bloqueo activo: {exc}"
                LOGGER.error(error)

            result = CheckResult(
                checked_at=moment,
                both_connected=both_connected,
                devices=devices,
                action="active_block",
                message=message,
                block_id=int(active["id"]),
                error=error,
            )
            self._set_last_check(result)
            return result.to_dict()

        if suppression:
            result = CheckResult(
                checked_at=moment,
                both_connected=both_connected,
                devices=devices,
                action="suppressed",
                message=(
                    "La automatización está pausada hasta "
                    f"{self.format_local(suppression['suppress_until'])}."
                ),
            )
            self._set_last_check(result)
            return result.to_dict()

        cooldown_raw = self.db.get_state("autoblock_cooldown_until")
        if cooldown_raw:
            try:
                cooldown_until = from_iso(cooldown_raw)
            except ValueError:
                cooldown_until = None
            if cooldown_until and moment < cooldown_until:
                result = CheckResult(
                    checked_at=moment,
                    both_connected=both_connected,
                    devices=devices,
                    action="just_unblocked",
                    message=(
                        "El bloqueo anterior acaba de expirar; no se re-bloquea "
                        f"hasta {self.format_local(cooldown_until)}."
                    ),
                )
                self._set_last_check(result)
                return result.to_dict()

        if not both_connected:
            result = CheckResult(
                checked_at=moment,
                both_connected=False,
                devices=devices,
                action="not_both_connected",
                message="No están ambos dispositivos conectados; no se bloquea.",
            )
            self._set_last_check(result)
            return result.to_dict()

        if use_dry_run:
            result = CheckResult(
                checked_at=moment,
                both_connected=True,
                devices=devices,
                action="dry_run_block",
                message=(
                    f"Ambos conectados. Se bloquearía {self.config.target.name} "
                    f"({self.config.target.mac_normalized}) durante "
                    f"{self.config.block_duration_hours:g} horas."
                ),
            )
            self._set_last_check(result)
            return result.to_dict()

        # Activa Deny y agrega la MAC del proyector a MAC Authentication.
        try:
            router_state = self.router.prepare_mac_auth_block(
                self.config.target.mac_normalized,
                ssid_index=self.config.mac_auth_ssid_index,
            )
        except RouterError as exc:
            result = CheckResult(
                checked_at=moment,
                both_connected=True,
                devices=devices,
                action="error",
                message="No se pudo crear el bloqueo en MAC Authentication.",
                error=str(exc),
            )
            self._set_last_check(result)
            return result.to_dict()

        planned_end = moment + timedelta(hours=self.config.block_duration_hours)
        try:
            block_id = self.db.create_block(
                mac=self.config.target.mac_normalized,
                device_name=self.config.target.name,
                started_at=moment,
                planned_end_at=planned_end,
                trigger="auto",
                router_rule_name=f"MAC_AUTH_SSID{self.config.mac_auth_ssid_index}",
                router_state=json.dumps(router_state, ensure_ascii=False),
                details=(
                    "Disparado porque "
                    + " y ".join(
                        self.config.devices[key].name
                        for key in self.config.monitored_devices
                    )
                    + " estaban conectados."
                ),
            )
            self.db.add_event(
                event_type="block",
                block_id=block_id,
                mac=self.config.target.mac_normalized,
                device_name=self.config.target.name,
                trigger="auto",
                actor_name="sistema",
                source="scheduler",
                message=(
                    "Bloqueo automático: ambos dispositivos conectados. "
                    f"Duración {self.config.block_duration_hours:g} h."
                ),
                created_at=moment,
            )
        except Exception:
            # Si la BD falla después de bloquear en el router, se intenta revertir.
            try:
                self.router.release_mac_auth_block(
                    self.config.target.mac_normalized, router_state
                )
            except Exception:
                LOGGER.exception(
                    "No se pudo revertir MAC Authentication tras fallo de BD."
                )
            raise

        result = CheckResult(
            checked_at=moment,
            both_connected=True,
            devices=devices,
            action="blocked",
            message=(
                f"{self.config.target.name} bloqueado hasta "
                f"{self.format_local(planned_end)}."
            ),
            block_id=block_id,
        )
        self._set_last_check(result)
        LOGGER.info("Bloqueo %s creado para %s.", block_id, self.config.target.mac_normalized)
        return result.to_dict()

    # ------------------------------------------------------------------
    # Acciones manuales
    # ------------------------------------------------------------------
    def manual_block(
        self,
        actor: ActorContext,
        reason: str | None = None,
        *,
        duration_minutes: int | None = None,
        until_end_of_day: bool = False,
        require_both_connected: bool = True,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        moment = ensure_utc(now or self.now_utc())
        self._validate_manual_duration(duration_minutes, until_end_of_day)

        active = self.db.get_active_block()
        if active:
            return {
                "ok": True,
                "already_active": True,
                "block_id": active["id"],
                "planned_end_local": self.format_local(active["planned_end_at"]),
                "message": "Ya existe un bloqueo activo.",
            }

        if require_both_connected:
            devices, both_connected = self.get_connected_devices()
            if not both_connected:
                raise ValueError(
                    "El proyector y la tablet no están conectados en este momento. "
                    "El bloqueo manual solo se permite cuando ambos están activos."
                )

        if until_end_of_day:
            planned_end = self.next_local_midnight(moment)
            duration_label = "por el resto del día"
        elif duration_minutes is not None:
            planned_end = moment + timedelta(minutes=duration_minutes)
            duration_label = f"por {duration_minutes} minutos"
        else:
            planned_end = moment + timedelta(hours=self.config.block_duration_hours)
            duration_label = f"por {self.config.block_duration_hours:g} horas"

        router_state = self.router.prepare_mac_auth_block(
            self.config.target.mac_normalized,
            ssid_index=self.config.mac_auth_ssid_index,
        )
        try:
            block_id = self.db.create_block(
                mac=self.config.target.mac_normalized,
                device_name=self.config.target.name,
                started_at=moment,
                planned_end_at=planned_end,
                trigger="manual",
                router_rule_name=f"MAC_AUTH_SSID{self.config.mac_auth_ssid_index}",
                router_state=json.dumps(router_state, ensure_ascii=False),
                details=f"{actor.as_details()}; duración={duration_label}",
            )
            base_message = reason or "Bloqueo manual solicitado."
            message = f"{base_message} ({duration_label})"
            self.db.add_event(
                event_type="block",
                block_id=block_id,
                mac=self.config.target.mac_normalized,
                device_name=self.config.target.name,
                trigger="manual",
                actor_name=actor.name,
                actor_ip=actor.ip,
                actor_mac=actor.mac,
                user_agent=actor.user_agent,
                source=actor.source,
                message=message,
                created_at=moment,
            )
        except Exception:
            try:
                self.router.release_mac_auth_block(
                    self.config.target.mac_normalized, router_state
                )
            except Exception:
                LOGGER.exception(
                    "No se pudo revertir MAC Authentication tras fallo de BD manual."
                )
            raise
        self.db.set_state("autoblock_cooldown_until", "")
        LOGGER.info(
            "Bloqueo manual %s creado por %s (%s).", block_id, actor.name, duration_label
        )
        return {
            "ok": True,
            "already_active": False,
            "block_id": block_id,
            "planned_end_local": self.format_local(planned_end),
            "duration_label": duration_label,
            "message": f"{self.config.target.name} bloqueado {duration_label}.",
        }

    def unblock_for_day(
        self,
        actor: ActorContext,
        reason: str | None = None,
        *,
        duration_minutes: int | None = None,
        until_end_of_day: bool = False,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        """Levanta el bloqueo y evita nuevos bloqueos por el tiempo elegido.

        Sin argumentos de duración mantiene el comportamiento histórico:
        levantar el bloqueo por el resto del día local.
        """
        moment = ensure_utc(now or self.now_utc())
        self._validate_manual_duration(duration_minutes, until_end_of_day)
        local_date = self.local_now(moment).date().isoformat()
        active = self.db.get_active_block()

        if until_end_of_day:
            suppression_until = self.next_local_midnight(moment)
            duration_label = "por el resto del día"
            suppression_mode = "rest_of_day"
        elif duration_minutes is not None:
            suppression_until = moment + timedelta(minutes=duration_minutes)
            duration_label = f"por {duration_minutes} minutos"
            suppression_mode = "minutes"
        else:
            suppression_until = self.next_local_midnight(moment)
            duration_label = "por el resto del día"
            suppression_mode = "rest_of_day"

        if active:
            try:
                state = self._block_router_state(active)
                self.router.release_mac_auth_block(active["mac"], state)
            except RouterError as exc:
                self._set_error(
                    f"No se pudo levantar el bloqueo manualmente: {exc}", moment
                )
                raise

            self.db.end_block(
                int(active["id"]),
                ended_at=moment,
                reason="manual",
                details=f"{actor.as_details()}; desbloqueo {duration_label}",
            )
            self.db.add_event(
                event_type="unblock",
                block_id=int(active["id"]),
                mac=active["mac"],
                device_name=active.get("device_name"),
                trigger="manual",
                actor_name=actor.name,
                actor_ip=actor.ip,
                actor_mac=actor.mac,
                user_agent=actor.user_agent,
                source=actor.source,
                message=(
                    reason
                    or f"Bloqueo levantado manualmente {duration_label}."
                ),
                created_at=moment,
            )
            event_type = "unblock"
            block_id = int(active["id"])
        else:
            self.db.add_event(
                event_type="manual_skip",
                mac=self.config.target.mac_normalized,
                device_name=self.config.target.name,
                trigger="manual",
                actor_name=actor.name,
                actor_ip=actor.ip,
                actor_mac=actor.mac,
                user_agent=actor.user_agent,
                source=actor.source,
                message=(
                    reason
                    or f"No había bloqueo activo; se desactiva la automatización {duration_label}."
                ),
                created_at=moment,
            )
            event_type = "manual_skip"
            block_id = None

        self.db.create_suppression(
            suppression_date=local_date,
            suppress_until=suppression_until,
            reason=reason,
            actor_name=actor.name,
            actor_ip=actor.ip,
            actor_mac=actor.mac,
            user_agent=actor.user_agent,
            source=actor.source,
            created_at=moment,
        )
        LOGGER.info(
            "Desbloqueo manual por %s; supresión %s hasta %s.",
            actor.name,
            duration_label,
            self.format_local(suppression_until),
        )
        return {
            "ok": True,
            "event_type": event_type,
            "block_id": block_id,
            "suppression_mode": suppression_mode,
            "duration_label": duration_label,
            "suppressed_until_local": self.format_local(suppression_until),
            "message": (
                f"Bloqueo levantado {duration_label}. "
                "La automatización se reanudará al terminar ese plazo."
            ),
        }

    # ------------------------------------------------------------------
    # Serialización para dashboard
    # ------------------------------------------------------------------
    def serialize_block(self, block: dict[str, Any], now: datetime | None = None) -> dict[str, Any]:
        moment = ensure_utc(now or self.now_utc())
        started = from_iso(block["started_at"])
        planned = from_iso(block["planned_end_at"])
        ended = from_iso(block["ended_at"]) if block.get("ended_at") else None
        duration = ((ended or moment) - started).total_seconds()
        remaining = max(0.0, (planned - moment).total_seconds())
        return {
            **block,
            "started_at_local": self.format_local(started),
            "planned_end_at_local": self.format_local(planned),
            "ended_at_local": self.format_local(ended),
            "duration_seconds": int(duration),
            "remaining_seconds": int(remaining),
            "status": "active" if ended is None else "closed",
        }

    def serialize_event(self, event: dict[str, Any]) -> dict[str, Any]:
        return {
            **event,
            "created_at_local": self.format_local(event.get("created_at")),
        }

    def get_status(self, now: datetime | None = None) -> dict[str, Any]:
        moment = ensure_utc(now or self.now_utc())
        state = self.db.get_all_state()
        last_check_at = state.get("last_check_at", {}).get("value")
        last_check_raw = state.get("last_check", {}).get("value")
        last_error_raw = state.get("last_error", {}).get("value")

        last_check = None
        if last_check_raw:
            try:
                last_check = json.loads(last_check_raw)
            except json.JSONDecodeError:
                last_check = None
        last_error = None
        if last_error_raw:
            try:
                last_error = json.loads(last_error_raw)
                last_error["at_local"] = self.format_local(last_error.get("at"))
            except json.JSONDecodeError:
                last_error = {"message": last_error_raw}

        active = self.db.get_active_block()
        suppression = self.db.get_active_suppression(moment)

        if last_check and last_check.get("devices"):
            devices = {
                key: {
                    "key": key,
                    "name": device.name,
                    "mac": device.mac_normalized,
                    "connected": None,
                    "ip": None,
                    "band": None,
                }
                for key, device in self.config.devices.items()
            }
            devices.update(last_check["devices"])
        else:
            devices = {
                key: {
                    "key": key,
                    "name": device.name,
                    "mac": device.mac_normalized,
                    "connected": None,
                    "ip": None,
                    "band": None,
                }
                for key, device in self.config.devices.items()
            }

        return {
            "now_local": self.format_local(moment),
            "last_check_at_local": self.format_local(last_check_at),
            "last_check": last_check,
            "last_error": last_error,
            "devices": devices,
            "active_block": self.serialize_block(active, moment) if active else None,
            "suppression": (
                {
                    **suppression,
                    "suppress_until_local": self.format_local(suppression["suppress_until"]),
                    "created_at_local": self.format_local(suppression.get("created_at")),
                }
                if suppression
                else None
            ),
            "automation": {
                "enabled": self.config.automation_enabled,
                "dry_run": self.config.automation_dry_run,
                "check_interval_minutes": self.config.check_interval_minutes,
                "block_duration_hours": self.config.block_duration_hours,
                "target_device": self.config.target_device,
                "target_name": self.config.target.name,
                "target_mac": self.config.target.mac_normalized,
                "timezone": self.config.timezone_name,
            },
        }
