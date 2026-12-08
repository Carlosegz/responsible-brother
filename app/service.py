"""Lógica de negocio: detección de dispositivos, bloqueo, desbloqueo y auditoría."""

from __future__ import annotations

import json
import logging
import threading
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Callable, Iterable, Optional

from .actors import ActorContext
from .config import AppConfig, DeviceConfig
from .db import Database
from .mac_auth import MacAuthCoordinator
from .router import RouterClient, RouterError
from .utils import ensure_utc, from_iso, normalize_mac, to_iso, utc_now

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
        self._parental_lock = threading.RLock()
        self.mac_auth = MacAuthCoordinator(
            router,
            database,
            ssid_index=config.mac_auth_ssid_index,
        )
        self._config_device_macs = {
            key: device.mac_normalized for key, device in config.devices.items()
        }
        self._apply_device_mac_overrides()
        # Fuerza una reconciliación al arrancar para reparar el router si quedó
        # una regla parental activa de una ejecución anterior.
        self.db.set_state("parental_last_reconcile", "")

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

    def _apply_device_mac_overrides(self) -> None:
        """Aplica las MAC vigentes guardadas en SQLite sobre config.yaml."""
        for row in self.db.get_device_macs():
            key = row["device_key"]
            if key not in self.config.devices:
                continue
            try:
                mac = normalize_mac(row["mac"])
            except ValueError:
                LOGGER.warning("MAC inválida en device_macs para %s: %s", key, row["mac"])
                continue
            current = self.config.devices[key]
            if current.mac_normalized == mac:
                continue
            self.config.devices[key] = DeviceConfig(
                key=current.key, name=current.name, mac=mac
            )
            LOGGER.info(
                "MAC de %s cargada desde SQLite: %s (config.yaml: %s).",
                current.name,
                mac,
                current.mac_normalized,
            )

    def device_mac(self, device_key: str) -> str:
        return self.config.devices[device_key].mac_normalized

    def _local_minute(self, moment: datetime) -> int:
        local = moment.astimezone(self.config.timezone)
        return local.hour * 60 + local.minute

    @staticmethod
    def _rule_days(rule: dict[str, Any]) -> set[int]:
        try:
            raw = json.loads(rule.get("days") or "[]")
        except (TypeError, ValueError):
            return set()
        result: set[int] = set()
        for value in raw:
            try:
                day_number = int(value)
            except (TypeError, ValueError):
                continue
            if 0 <= day_number <= 6:
                result.add(day_number)
        return result

    def _rule_occurrence_date(
        self, rule: dict[str, Any], moment: datetime
    ) -> date | None:
        """Fecha local en que empezó la ocurrencia activa, si la hay."""
        if not rule.get("enabled"):
            return None
        local = moment.astimezone(self.config.timezone)
        minute = local.hour * 60 + local.minute
        weekday = local.weekday()
        days = self._rule_days(rule)
        start = int(rule["start_minute"])
        end = int(rule["end_minute"])

        if start == end:
            return local.date() if weekday in days else None

        if start < end:
            active = weekday in days and start <= minute < end
            return local.date() if active else None

        # Rango que cruza medianoche: 22:00 -> 02:00.
        if weekday in days and minute >= start:
            return local.date()
        previous_weekday = (weekday - 1) % 7
        if previous_weekday in days and minute < end:
            return local.date() - timedelta(days=1)
        return None

    def _rule_is_skipped(
        self, rule: dict[str, Any], occurrence: date, moment: datetime
    ) -> bool:
        rule_id = int(rule["id"])
        current_date = self.local_now(moment).date().isoformat()
        return self.db.is_parental_rule_skipped(
            rule_id, occurrence.isoformat()
        ) or self.db.is_parental_rule_skipped(rule_id, current_date)

    def _rule_active_at(self, rule: dict[str, Any], moment: datetime) -> bool:
        occurrence = self._rule_occurrence_date(rule, moment)
        if occurrence is None:
            return False
        return not self._rule_is_skipped(rule, occurrence, moment)

    def _rule_next_start(
        self, rule: dict[str, Any], moment: datetime
    ) -> datetime | None:
        if not rule.get("enabled"):
            return None
        days = self._rule_days(rule)
        if not days:
            return None
        start_minute = int(rule["start_minute"])
        local = moment.astimezone(self.config.timezone)
        for offset in range(0, 9):
            day = local.date() + timedelta(days=offset)
            if day.weekday() not in days:
                continue
            if self.db.is_parental_rule_skipped(int(rule["id"]), day.isoformat()):
                continue
            candidate = datetime.combine(
                day,
                time(hour=start_minute // 60, minute=start_minute % 60),
                tzinfo=self.config.timezone,
            ).astimezone(timezone.utc)
            if candidate > moment:
                return candidate
        return None

    def _active_parental_rules(self, moment: datetime) -> list[dict[str, Any]]:
        return [
            rule
            for rule in self.db.list_parental_rules()
            if self._rule_active_at(rule, moment)
        ]

    def _parental_desired_macs(self, moment: datetime) -> set[str]:
        desired: set[str] = set()
        for rule in self._active_parental_rules(moment):
            device_key = rule["device_key"]
            if device_key in self.config.devices:
                desired.add(self.device_mac(device_key))
        return desired

    def _active_block_macs(
        self, moment: datetime, exclude_block_ids: Iterable[int] = ()
    ) -> set[str]:
        excluded = set(exclude_block_ids)
        desired: set[str] = set()
        for block in self.db.get_active_blocks():
            if int(block["id"]) in excluded:
                continue
            if from_iso(block["planned_end_at"]) <= moment:
                continue
            desired.add(normalize_mac(block["mac"]))
        return desired

    def _desired_macs(
        self, moment: datetime, exclude_block_ids: Iterable[int] = ()
    ) -> set[str]:
        return self._parental_desired_macs(moment) | self._active_block_macs(
            moment, exclude_block_ids
        )

    def _reconcile_mac_auth(
        self,
        moment: datetime,
        *,
        reason: str,
        exclude_block_ids: Iterable[int] = (),
    ) -> dict[str, Any]:
        return self.mac_auth.reconcile(
            self._desired_macs(moment, exclude_block_ids),
            reason=reason,
            now=moment,
        )

    def _set_autoblock_cooldown(self, moment: datetime) -> datetime:
        cooldown_until = moment + timedelta(
            seconds=self.config.check_interval_seconds
        )
        self.db.set_state("autoblock_cooldown_until", to_iso(cooldown_until))
        return cooldown_until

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
    # Expiración de bloqueos programados
    # ------------------------------------------------------------------
    def process_expirations(
        self, now: datetime | None = None, dry_run: bool = False
    ) -> list[dict[str, Any]]:
        moment = ensure_utc(now or self.now_utc())
        expired_blocks = [
            block
            for block in self.db.get_active_blocks()
            if from_iso(block["planned_end_at"]) <= moment
        ]
        if not expired_blocks:
            return []

        if dry_run:
            return [
                {
                    "block_id": block["id"],
                    "mac": block["mac"],
                    "would_unblock": True,
                    "planned_end_at": block["planned_end_at"],
                }
                for block in expired_blocks
            ]

        expired_ids = {int(block["id"]) for block in expired_blocks}
        try:
            self._reconcile_mac_auth(
                moment,
                reason="expiración de bloqueo",
                exclude_block_ids=expired_ids,
            )
        except RouterError as exc:
            self._set_error(
                "No se pudo levantar automáticamente el bloqueo: " + str(exc),
                moment,
            )
            raise

        for block in expired_blocks:
            self.db.end_block(
                int(block["id"]),
                ended_at=moment,
                reason="auto_expiry",
                details="Bloqueo finalizado en su hora programada.",
            )
            self.db.add_event(
                event_type="unblock",
                block_id=int(block["id"]),
                mac=block["mac"],
                device_name=block.get("device_name"),
                trigger="auto_expiry",
                actor_name="sistema",
                source="scheduler",
                message="Bloqueo finalizado al cumplirse su hora de desbloqueo.",
                created_at=moment,
            )

        self.db.set_state(
            "last_expiration",
            json.dumps(
                {
                    "block_id": int(expired_blocks[-1]["id"]),
                    "at": to_iso(moment),
                    "mac": expired_blocks[-1]["mac"],
                },
                ensure_ascii=False,
            ),
        )
        # Evita re-bloquear de inmediato: deja libre al menos un intervalo de chequeo.
        self._set_autoblock_cooldown(moment)
        LOGGER.info(
            "Bloqueos expirados: %s.", ", ".join(str(b["id"]) for b in expired_blocks)
        )
        return [
            {
                "block_id": int(block["id"]),
                "mac": block["mac"],
                "unblocked": True,
                "at": to_iso(moment),
            }
            for block in expired_blocks
        ]

    # ------------------------------------------------------------------
    # Reglas parentales propias
    # ------------------------------------------------------------------
    def process_parental(
        self, now: datetime | None = None, dry_run: bool = False
    ) -> dict[str, Any]:
        """Actualiza sesiones y aplica las reglas parentales activas."""
        with self._parental_lock:
            return self._process_parental(now=now, dry_run=dry_run)

    def _process_parental(
        self, now: datetime | None = None, dry_run: bool = False
    ) -> dict[str, Any]:
        moment = ensure_utc(now or self.now_utc())
        rules = self.db.list_parental_rules()
        rule_ids = {int(rule["id"]) for rule in rules}
        open_sessions = {
            int(session["rule_id"]): session
            for session in self.db.get_open_parental_sessions()
        }
        desired: set[str] = set()
        active_rule_ids: set[int] = set()
        opened = 0
        closed = 0
        skipped_rule_ids: set[int] = set()

        for rule in rules:
            rule_id = int(rule["id"])
            device_key = rule["device_key"]
            if device_key not in self.config.devices:
                continue
            mac = self.device_mac(device_key)
            occurrence = self._rule_occurrence_date(rule, moment)
            active = occurrence is not None and not self._rule_is_skipped(
                rule, occurrence, moment
            )
            if active:
                active_rule_ids.add(rule_id)
                desired.add(mac)
            if occurrence is not None and not active:
                skipped_rule_ids.add(rule_id)

            if dry_run:
                continue

            session = open_sessions.get(rule_id)
            if active:
                if session and normalize_mac(session["mac"]) != mac:
                    self.db.close_parental_session(
                        int(session["id"]),
                        ended_at=moment,
                        end_reason="mac_change",
                    )
                    closed += 1
                    session = None
                if not session:
                    self.db.open_parental_session(
                        rule_id=rule_id,
                        device_key=device_key,
                        mac=mac,
                        started_at=moment,
                    )
                    opened += 1
            elif session:
                if not rule.get("enabled"):
                    reason = "disabled"
                elif occurrence is not None:
                    reason = "skipped"
                else:
                    reason = "window_end"
                self.db.close_parental_session(
                    int(session["id"]),
                    ended_at=moment,
                    end_reason=reason,
                )
                closed += 1

        # Cierra sesiones huérfanas de reglas eliminadas.
        if not dry_run:
            for rule_id, session in open_sessions.items():
                if rule_id not in rule_ids:
                    self.db.close_parental_session(
                        int(session["id"]),
                        ended_at=moment,
                        end_reason="rule_deleted",
                    )
                    closed += 1

        previous_raw = self.db.get_state("parental_desired_macs")
        previous: set[str] = set()
        if previous_raw:
            try:
                previous = {normalize_mac(mac) for mac in json.loads(previous_raw)}
            except (TypeError, ValueError):
                previous = set()
        last_raw = self.db.get_state("parental_last_reconcile")
        last_reconcile: datetime | None = None
        if last_raw:
            try:
                last_reconcile = from_iso(last_raw)
            except ValueError:
                last_reconcile = None
        needs_reconcile = desired != previous or (
            bool(desired)
            and (
                last_reconcile is None
                or (moment - last_reconcile).total_seconds() >= 300
            )
        )
        reconciled = False
        if needs_reconcile and not dry_run:
            self.mac_auth.reconcile(
                self._desired_macs(moment),
                reason="reglas parentales",
                now=moment,
            )
            self.db.set_state("parental_last_reconcile", to_iso(moment))
            reconciled = True
        if not dry_run:
            self.db.set_state(
                "parental_desired_macs", json.dumps(sorted(desired))
            )

        return {
            "checked_at": to_iso(moment),
            "active_rule_ids": sorted(active_rule_ids),
            "skipped_rule_ids": sorted(skipped_rule_ids),
            "desired_macs": sorted(desired),
            "sessions_opened": opened,
            "sessions_closed": closed,
            "reconciled": reconciled,
        }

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
                    "Se levantó el bloqueo programado. "
                    "No se vuelve a bloquear en este mismo ciclo."
                ),
            )
            self._set_last_check(result)
            return result.to_dict()

        if active:
            message = "Ya existe un bloqueo activo; se espera su expiración."
            error = None
            if not use_dry_run:
                try:
                    self._reconcile_mac_auth(
                        moment, reason="verificación de bloqueo activo"
                    )
                except RouterError as exc:
                    error = (
                        "No se pudo verificar/reaplicar el bloqueo activo: "
                        f"{exc}"
                    )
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

        # Aplica la unión de bloqueos y reglas parentales en MAC Authentication.
        try:
            router_result = self.mac_auth.reconcile(
                self._desired_macs(moment) | {self.config.target.mac_normalized},
                reason="bloqueo automático",
                now=moment,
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
                router_state=json.dumps(router_result, ensure_ascii=False),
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
                self._reconcile_mac_auth(
                    moment, reason="reversión por fallo de BD"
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

        router_result = self.mac_auth.reconcile(
            self._desired_macs(moment) | {self.config.target.mac_normalized},
            reason="bloqueo manual",
            now=moment,
        )
        try:
            block_id = self.db.create_block(
                mac=self.config.target.mac_normalized,
                device_name=self.config.target.name,
                started_at=moment,
                planned_end_at=planned_end,
                trigger="manual",
                router_rule_name=f"MAC_AUTH_SSID{self.config.mac_auth_ssid_index}",
                router_state=json.dumps(router_result, ensure_ascii=False),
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
                self._reconcile_mac_auth(
                    moment, reason="reversión por fallo de BD manual"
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

        still_blocked_by_parental = False
        if active:
            desired_without_block = self._desired_macs(
                moment, exclude_block_ids={int(active["id"])}
            )
            still_blocked_by_parental = (
                normalize_mac(active["mac"]) in desired_without_block
            )
            try:
                self.mac_auth.reconcile(
                    desired_without_block,
                    reason="desbloqueo manual",
                    now=moment,
                )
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
            message = reason or f"Bloqueo levantado manualmente {duration_label}."
            if still_blocked_by_parental:
                message += " Una regla parental sigue bloqueando este dispositivo."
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
                message=message,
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
        message = (
            f"Bloqueo levantado {duration_label}. "
            "La automatización se reanudará al terminar ese plazo."
        )
        if still_blocked_by_parental:
            message += " El dispositivo sigue bloqueado por una regla parental."
        return {
            "ok": True,
            "event_type": event_type,
            "block_id": block_id,
            "suppression_mode": suppression_mode,
            "duration_label": duration_label,
            "suppressed_until_local": self.format_local(suppression_until),
            "parental_still_blocking": still_blocked_by_parental,
            "message": message,
        }

    # ------------------------------------------------------------------
    # Edición / programación del bloqueo activo
    # ------------------------------------------------------------------
    def edit_active_block(
        self,
        actor: ActorContext,
        *,
        mode: str,
        reason: str | None = None,
        block_id: int | None = None,
        duration_minutes: int | None = None,
        until_end_of_day: bool = False,
        end_at_local: str | None = None,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        moment = ensure_utc(now or self.now_utc())
        active = self.db.get_block(block_id) if block_id is not None else self.db.get_active_block()
        if not active or active.get("ended_at"):
            raise ValueError("No hay un bloqueo activo para editar.")
        active_id = int(active["id"])
        old_end = from_iso(active["planned_end_at"])
        target_mac = normalize_mac(active["mac"])

        if mode not in {"now", "minutes", "rest_of_day", "datetime"}:
            raise ValueError("Modo de edición de bloqueo inválido.")

        if mode == "minutes":
            if (
                isinstance(duration_minutes, bool)
                or not isinstance(duration_minutes, int)
                or duration_minutes < 1
                or duration_minutes > 10080
            ):
                raise ValueError("Los minutos deben estar entre 1 y 10080.")
            if until_end_of_day:
                raise ValueError("Elige una sola opción de duración.")
            new_end = moment + timedelta(minutes=duration_minutes)
            label = f"en {duration_minutes} minutos"
        elif mode == "rest_of_day":
            new_end = self.next_local_midnight(moment)
            label = "al final del día"
        elif mode == "datetime":
            raw = (end_at_local or "").strip()
            if not raw:
                raise ValueError("Debes indicar la fecha y hora de desbloqueo.")
            try:
                parsed = datetime.fromisoformat(raw)
            except ValueError as exc:
                raise ValueError(
                    "La fecha y hora de desbloqueo no tienen un formato válido."
                ) from exc
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=self.config.timezone)
            new_end = parsed.astimezone(timezone.utc)
            label = f"a las {self.format_local(new_end)}"
        else:
            new_end = moment
            label = "ahora"

        if new_end <= moment:
            desired_without_block = self._desired_macs(
                moment, exclude_block_ids={active_id}
            )
            still_parental = target_mac in desired_without_block
            self.mac_auth.reconcile(
                desired_without_block,
                reason="bloqueo terminado manualmente",
                now=moment,
            )
            self.db.end_block(
                active_id,
                ended_at=moment,
                reason="edited_now",
                details=f"{actor.as_details()}; terminado ahora",
            )
            cooldown_until = self._set_autoblock_cooldown(moment)
            message = "Bloqueo terminado ahora."
            if still_parental:
                message += " Una regla parental sigue bloqueando este dispositivo."
            self.db.add_event(
                event_type="block_edit",
                block_id=active_id,
                mac=active["mac"],
                device_name=active.get("device_name"),
                trigger="manual",
                actor_name=actor.name,
                actor_ip=actor.ip,
                actor_mac=actor.mac,
                user_agent=actor.user_agent,
                source=actor.source,
                message=reason or message,
                created_at=moment,
            )
            LOGGER.info(
                "Bloqueo %s terminado manualmente por %s.", active_id, actor.name
            )
            return {
                "ok": True,
                "block_id": active_id,
                "mode": "now",
                "message": message,
                "cooldown_until_local": self.format_local(cooldown_until),
                "parental_still_blocking": still_parental,
            }

        if not self.db.update_block_planned_end(
            active_id,
            planned_end_at=new_end,
            details=(
                f"{actor.as_details()}; fin cambiado de "
                f"{self.format_local(old_end)} a {self.format_local(new_end)}"
            ),
        ):
            raise ValueError("No se pudo actualizar el bloqueo activo.")

        message = (
            f"Desbloqueo programado {label}."
            if mode == "datetime"
            else f"Bloqueo acotado {label}."
        )
        self.db.add_event(
            event_type="block_edit",
            block_id=active_id,
            mac=active["mac"],
            device_name=active.get("device_name"),
            trigger="manual",
            actor_name=actor.name,
            actor_ip=actor.ip,
            actor_mac=actor.mac,
            user_agent=actor.user_agent,
            source=actor.source,
            message=(
                (reason + " · " if reason else "")
                + f"Fin cambiado de {self.format_local(old_end)} "
                f"a {self.format_local(new_end)}."
            ),
            created_at=moment,
        )
        LOGGER.info(
            "Bloqueo %s re programado de %s a %s por %s.",
            active_id,
            self.format_local(old_end),
            self.format_local(new_end),
            actor.name,
        )
        updated = self.db.get_block(active_id) or active
        return {
            "ok": True,
            "block_id": active_id,
            "mode": mode,
            "message": message,
            "old_planned_end_local": self.format_local(old_end),
            "planned_end_local": self.format_local(new_end),
            "block": self.serialize_block(updated, moment),
        }

    # ------------------------------------------------------------------
    # Descubrimiento y cambio de MAC de la tablet
    # ------------------------------------------------------------------
    def find_mac_candidates(
        self, device_key: str = "tablet", now: datetime | None = None
    ) -> dict[str, Any]:
        if device_key not in self.config.devices:
            raise ValueError(f"Dispositivo desconocido: {device_key}")
        moment = ensure_utc(now or self.now_utc())
        device = self.config.devices[device_key]
        clients = self.router.get_clients()
        states, _ = self._build_device_states(clients)
        connected = bool(states[device_key]["connected"])
        result = {
            "device_key": device_key,
            "device_name": device.name,
            "current_mac": device.mac_normalized,
            "connected": connected,
            "checked_at": to_iso(moment),
            "candidates": [],
            "devices": [],
        }
        if connected:
            return result

        network_devices = self.router.get_network_devices()
        for found in network_devices:
            matches = "ipad" in found.name.lower()
            item = {
                "name": found.name,
                "ip": found.ip,
                "mac": found.mac,
                "matches": matches,
                "is_current": found.mac == device.mac_normalized,
            }
            result["devices"].append(item)
            if matches and found.mac != device.mac_normalized:
                result["candidates"].append(item)
        return result

    def update_device_mac(
        self,
        actor: ActorContext,
        *,
        device_key: str,
        new_mac: str,
        detected_name: str | None = None,
        detected_ip: str | None = None,
        reason: str | None = None,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        moment = ensure_utc(now or self.now_utc())
        if device_key not in self.config.devices:
            raise ValueError(f"Dispositivo desconocido: {device_key}")
        normalized = normalize_mac(new_mac)
        current = self.config.devices[device_key]
        old_mac = current.mac_normalized
        if normalized == old_mac:
            raise ValueError("La MAC indicada es la misma que ya está configurada.")

        change_id = self.db.record_mac_change(
            device_key=device_key,
            old_mac=old_mac,
            new_mac=normalized,
            detected_name=detected_name,
            detected_ip=detected_ip,
            source=actor.source,
            actor_name=actor.name,
            actor_ip=actor.ip,
            actor_mac=actor.mac,
            user_agent=actor.user_agent,
            reason=reason,
            created_at=moment,
        )
        self.config.devices[device_key] = DeviceConfig(
            key=current.key, name=current.name, mac=normalized
        )

        for block in self.db.get_active_blocks():
            if normalize_mac(block["mac"]) == old_mac:
                self.db.update_block_mac(
                    int(block["id"]),
                    mac=normalized,
                    details=f"MAC actualizada de {old_mac} a {normalized}",
                )

        sync_error = None
        try:
            self.mac_auth.reconcile(
                self._desired_macs(moment),
                reason="cambio de MAC",
                now=moment,
            )
            self.db.set_state(
                "parental_desired_macs",
                json.dumps(sorted(self._parental_desired_macs(moment))),
            )
            self.db.set_state("parental_last_reconcile", to_iso(moment))
        except RouterError as exc:
            sync_error = str(exc)
            self._set_error(
                f"MAC actualizada en la app, pero el router no se sincronizó: {exc}",
                moment,
            )

        self.db.add_event(
            event_type="mac_change",
            mac=normalized,
            device_name=current.name,
            trigger="manual",
            actor_name=actor.name,
            actor_ip=actor.ip,
            actor_mac=actor.mac,
            user_agent=actor.user_agent,
            source=actor.source,
            message=(
                (reason + " · " if reason else "")
                + f"MAC cambiada de {old_mac} a {normalized}"
                + (f" ({detected_name})" if detected_name else "")
            ),
            created_at=moment,
        )
        LOGGER.info(
            "MAC de %s actualizada de %s a %s por %s.",
            current.name,
            old_mac,
            normalized,
            actor.name,
        )
        return {
            "ok": True,
            "change_id": change_id,
            "device_key": device_key,
            "old_mac": old_mac,
            "new_mac": normalized,
            "sync_error": sync_error,
            "message": (
                f"MAC de {current.name} actualizada a {normalized}."
                + (
                    " El router se sincronizará en el próximo ciclo."
                    if sync_error
                    else ""
                )
            ),
        }

    def get_mac_management(
        self, device_key: str = "tablet", now: datetime | None = None
    ) -> dict[str, Any]:
        moment = ensure_utc(now or self.now_utc())
        if device_key not in self.config.devices:
            raise ValueError(f"Dispositivo desconocido: {device_key}")
        device = self.config.devices[device_key]
        override = self.db.get_device_mac(device_key)
        state = self.db.get_all_state()
        last_check = None
        raw = state.get("last_check", {}).get("value")
        if raw:
            try:
                last_check = json.loads(raw)
            except json.JSONDecodeError:
                last_check = None
        connected = None
        device_state = (last_check or {}).get("devices", {}).get(device_key)
        if device_state is not None:
            connected = bool(device_state.get("connected"))

        changes = [
            change
            for change in self.db.all_mac_changes()
            if change["device_key"] == device_key
        ]
        average_days = None
        if len(changes) >= 2:
            intervals = []
            for previous, current in zip(changes, changes[1:]):
                delta = from_iso(current["created_at"]) - from_iso(
                    previous["created_at"]
                )
                intervals.append(delta.total_seconds() / 86400.0)
            average_days = sum(intervals) / len(intervals)

        local_now = moment.astimezone(self.config.timezone)
        month_keys: list[str] = []
        month_labels: list[str] = []
        year, month = local_now.year, local_now.month
        for offset in range(11, -1, -1):
            target = month - offset
            target_year = year
            while target <= 0:
                target += 12
                target_year -= 1
            month_keys.append(f"{target_year:04d}-{target:02d}")
            month_labels.append(f"{target:02d}/{str(target_year)[2:]}")
        month_counts = {key: 0 for key in month_keys}
        for change in changes:
            local = from_iso(change["created_at"]).astimezone(self.config.timezone)
            key = f"{local.year:04d}-{local.month:02d}"
            if key in month_counts:
                month_counts[key] += 1

        device_changes = [
            change for change in self.db.all_mac_changes() if change["device_key"] == device_key
        ]
        recent = [
            {
                **change,
                "created_at_local": self.format_local(change["created_at"]),
            }
            for change in reversed(device_changes[-20:])
        ]
        return {
            "device_key": device_key,
            "device_name": device.name,
            "current_mac": device.mac_normalized,
            "config_mac": self._config_device_macs.get(
                device_key, device.mac_normalized
            ),
            "has_override": override is not None,
            "connected": connected,
            "can_detect": connected is False,
            "stats": {
                "total_changes": len(changes),
                "average_days": round(average_days, 2)
                if average_days is not None
                else None,
                "last_change_local": self.format_local(changes[-1]["created_at"])
                if changes
                else None,
            },
            "chart": {
                "labels": month_labels,
                "values": [month_counts[key] for key in month_keys],
            },
            "recent_changes": recent,
        }

    # ------------------------------------------------------------------
    # CRUD de reglas parentales
    # ------------------------------------------------------------------
    @staticmethod
    def _format_minute(minute: int) -> str:
        if minute >= 1440:
            return "24:00"
        return f"{minute // 60:02d}:{minute % 60:02d}"

    @staticmethod
    def _validate_parental_payload(
        *,
        device_key: str,
        name: str,
        days: Iterable[int],
        start_minute: int,
        end_minute: int,
        devices: dict[str, DeviceConfig],
    ) -> tuple[str, list[int], int, int]:
        if device_key not in devices:
            raise ValueError("Selecciona un dispositivo válido.")
        clean_name = (name or "").strip()
        if not clean_name:
            raise ValueError("El nombre de la regla no puede estar vacío.")
        if len(clean_name) > 60:
            raise ValueError("El nombre de la regla no puede superar 60 caracteres.")
        clean_days: list[int] = []
        for value in days:
            if isinstance(value, bool):
                raise ValueError("Día inválido.")
            try:
                day = int(value)
            except (TypeError, ValueError) as exc:
                raise ValueError("Día inválido.") from exc
            if day < 0 or day > 6:
                raise ValueError("Los días deben estar entre 0 (lunes) y 6 (domingo).")
            if day not in clean_days:
                clean_days.append(day)
        if not clean_days:
            raise ValueError("Selecciona al menos un día.")
        clean_days.sort()
        try:
            start = int(start_minute)
            end = int(end_minute)
        except (TypeError, ValueError) as exc:
            raise ValueError("Las horas de la regla no son válidas.") from exc
        if start < 0 or start > 1439:
            raise ValueError("La hora de inicio debe estar entre 00:00 y 23:59.")
        if end < 0 or end > 1440:
            raise ValueError("La hora de fin debe estar entre 00:00 y 24:00.")
        if start == end:
            raise ValueError("La hora de inicio y fin no pueden ser iguales.")
        return clean_name, clean_days, start, end

    def _serialize_parental_rule(
        self, rule: dict[str, Any], moment: datetime
    ) -> dict[str, Any]:
        device_key = rule["device_key"]
        device = self.config.devices.get(device_key)
        days = sorted(self._rule_days(rule))
        occurrence = self._rule_occurrence_date(rule, moment)
        skipped_today = self.db.is_parental_rule_skipped(
            int(rule["id"]), self.local_now(moment).date().isoformat()
        )
        active_now = self._rule_active_at(rule, moment)
        next_start = self._rule_next_start(rule, moment)
        if not rule.get("enabled"):
            status = "disabled"
        elif skipped_today:
            status = "skipped"
        elif active_now:
            status = "active"
        else:
            status = "scheduled"
        return {
            **rule,
            "enabled": bool(rule.get("enabled")),
            "days": days,
            "device_name": device.name if device else device_key,
            "device_mac": device.mac_normalized if device else None,
            "start_time": self._format_minute(int(rule["start_minute"])),
            "end_time": self._format_minute(int(rule["end_minute"])),
            "start_minute": int(rule["start_minute"]),
            "end_minute": int(rule["end_minute"]),
            "active_now": active_now,
            "skipped_today": skipped_today,
            "status": status,
            "next_start_local": self.format_local(next_start) if next_start else None,
            "created_at_local": self.format_local(rule.get("created_at")),
            "updated_at_local": self.format_local(rule.get("updated_at")),
        }

    def create_parental_rule(
        self,
        actor: ActorContext,
        *,
        device_key: str,
        name: str,
        days: Iterable[int],
        start_minute: int,
        end_minute: int,
        enabled: bool = True,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        moment = ensure_utc(now or self.now_utc())
        clean_name, clean_days, start, end = self._validate_parental_payload(
            device_key=device_key,
            name=name,
            days=days,
            start_minute=start_minute,
            end_minute=end_minute,
            devices=self.config.devices,
        )
        rule_id = self.db.create_parental_rule(
            device_key=device_key,
            name=clean_name,
            days=clean_days,
            start_minute=start,
            end_minute=end,
            enabled=enabled,
            created_at=moment,
        )
        self.db.add_parental_event(
            event_type="created",
            rule_id=rule_id,
            device_key=device_key,
            actor_name=actor.name,
            actor_ip=actor.ip,
            actor_mac=actor.mac,
            user_agent=actor.user_agent,
            source=actor.source,
            message=f"Regla '{clean_name}' creada.",
            created_at=moment,
        )
        self._reset_parental_reconcile()
        sync_error = self._apply_parental_safely(moment)
        rule = self._serialize_parental_rule(
            self.db.get_parental_rule(rule_id), moment
        )
        rule["sync_error"] = sync_error
        return rule

    def update_parental_rule(
        self,
        actor: ActorContext,
        rule_id: int,
        *,
        device_key: str,
        name: str,
        days: Iterable[int],
        start_minute: int,
        end_minute: int,
        enabled: bool,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        moment = ensure_utc(now or self.now_utc())
        rule = self.db.get_parental_rule(rule_id)
        if not rule:
            raise ValueError("La regla parental no existe.")
        clean_name, clean_days, start, end = self._validate_parental_payload(
            device_key=device_key,
            name=name,
            days=days,
            start_minute=start_minute,
            end_minute=end_minute,
            devices=self.config.devices,
        )
        self.db.close_open_parental_sessions(
            rule_id=rule_id,
            ended_at=moment,
            end_reason="rule_updated",
        )
        self.db.update_parental_rule(
            rule_id,
            device_key=device_key,
            name=clean_name,
            days=clean_days,
            start_minute=start,
            end_minute=end,
            enabled=enabled,
            updated_at=moment,
        )
        self.db.add_parental_event(
            event_type="updated",
            rule_id=rule_id,
            device_key=device_key,
            actor_name=actor.name,
            actor_ip=actor.ip,
            actor_mac=actor.mac,
            user_agent=actor.user_agent,
            source=actor.source,
            message=f"Regla '{clean_name}' actualizada.",
            created_at=moment,
        )
        self._reset_parental_reconcile()
        sync_error = self._apply_parental_safely(moment)
        updated = self._serialize_parental_rule(
            self.db.get_parental_rule(rule_id), moment
        )
        updated["sync_error"] = sync_error
        return updated

    def delete_parental_rule(
        self,
        actor: ActorContext,
        rule_id: int,
        *,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        moment = ensure_utc(now or self.now_utc())
        rule = self.db.get_parental_rule(rule_id)
        if not rule:
            raise ValueError("La regla parental no existe.")
        self.db.close_open_parental_sessions(
            rule_id=rule_id,
            ended_at=moment,
            end_reason="rule_deleted",
        )
        self.db.delete_parental_rule(rule_id)
        self.db.add_parental_event(
            event_type="deleted",
            rule_id=rule_id,
            device_key=rule["device_key"],
            actor_name=actor.name,
            actor_ip=actor.ip,
            actor_mac=actor.mac,
            user_agent=actor.user_agent,
            source=actor.source,
            message=f"Regla '{rule['name']}' eliminada.",
            created_at=moment,
        )
        self._reset_parental_reconcile()
        sync_error = self._apply_parental_safely(moment)
        return {
            "ok": True,
            "rule_id": rule_id,
            "message": "Regla eliminada.",
            "sync_error": sync_error,
        }

    def set_parental_rule_enabled(
        self,
        actor: ActorContext,
        rule_id: int,
        enabled: bool,
        *,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        moment = ensure_utc(now or self.now_utc())
        rule = self.db.get_parental_rule(rule_id)
        if not rule:
            raise ValueError("La regla parental no existe.")
        if not enabled:
            self.db.close_open_parental_sessions(
                rule_id=rule_id,
                ended_at=moment,
                end_reason="disabled",
            )
        self.db.set_parental_rule_enabled(rule_id, enabled, updated_at=moment)
        self.db.add_parental_event(
            event_type="enabled" if enabled else "disabled",
            rule_id=rule_id,
            device_key=rule["device_key"],
            actor_name=actor.name,
            actor_ip=actor.ip,
            actor_mac=actor.mac,
            user_agent=actor.user_agent,
            source=actor.source,
            message=(
                f"Regla '{rule['name']}' "
                + ("habilitada." if enabled else "deshabilitada.")
            ),
            created_at=moment,
        )
        self._reset_parental_reconcile()
        sync_error = self._apply_parental_safely(moment)
        updated = self._serialize_parental_rule(
            self.db.get_parental_rule(rule_id), moment
        )
        updated["sync_error"] = sync_error
        return updated

    def set_parental_skip(
        self,
        actor: ActorContext,
        rule_id: int,
        skip: bool,
        *,
        reason: str | None = None,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        moment = ensure_utc(now or self.now_utc())
        rule = self.db.get_parental_rule(rule_id)
        if not rule:
            raise ValueError("La regla parental no existe.")
        skip_date = self.local_now(moment).date().isoformat()
        if skip:
            self.db.set_parental_skip(
                rule_id,
                skip_date,
                reason=reason,
                actor_name=actor.name,
                actor_ip=actor.ip,
                actor_mac=actor.mac,
                user_agent=actor.user_agent,
                source=actor.source,
                created_at=moment,
            )
        else:
            self.db.remove_parental_skip(rule_id, skip_date)
        self.db.add_parental_event(
            event_type="skipped" if skip else "unskipped",
            rule_id=rule_id,
            device_key=rule["device_key"],
            actor_name=actor.name,
            actor_ip=actor.ip,
            actor_mac=actor.mac,
            user_agent=actor.user_agent,
            source=actor.source,
            message=(
                (reason + " · " if reason else "")
                + (
                    f"Regla '{rule['name']}' omitida hoy."
                    if skip
                    else f"Regla '{rule['name']}' reactivada hoy."
                )
            ),
            created_at=moment,
        )
        self._reset_parental_reconcile()
        sync_error = self._apply_parental_safely(moment)
        updated = self._serialize_parental_rule(
            self.db.get_parental_rule(rule_id), moment
        )
        updated["sync_error"] = sync_error
        return updated

    def _reset_parental_reconcile(self) -> None:
        # Solo se invalida la marca de tiempo: el conjunto deseado anterior se
        # conserva para detectar que hay que retirar MACs del router.
        self.db.set_state("parental_last_reconcile", "")

    def _apply_parental_safely(self, moment: datetime) -> str | None:
        try:
            self.process_parental(moment)
            return None
        except RouterError as exc:
            self._set_error(
                f"Regla parental guardada, pero el router no se sincronizó: {exc}",
                moment,
            )
            return str(exc)

    def get_parental_status(self, now: datetime | None = None) -> dict[str, Any]:
        moment = ensure_utc(now or self.now_utc())
        rules = [
            self._serialize_parental_rule(rule, moment)
            for rule in self.db.list_parental_rules()
        ]
        active_rules = [rule for rule in rules if rule["active_now"]]
        skipped = [rule for rule in rules if rule["skipped_today"]]
        stats = {
            "rules_count": len(rules),
            "enabled_count": sum(1 for rule in rules if rule["enabled"]),
            "active_now_count": len(active_rules),
            "skipped_today_count": len(skipped),
            "blocked_devices": sorted(
                {rule["device_key"] for rule in active_rules}
            ),
        }
        chart = self._parental_chart(moment)
        events = [
            {
                **event,
                "created_at_local": self.format_local(event.get("created_at")),
                "device_name": (
                    self.config.devices[event["device_key"]].name
                    if event.get("device_key") in self.config.devices
                    else event.get("device_key")
                ),
            }
            for event in self.db.recent_parental_events(50)
        ]
        return {
            "rules": rules,
            "stats": stats,
            "chart": chart,
            "recent_events": events,
        }

    def _parental_chart(self, moment: datetime, days: int = 14) -> dict[str, Any]:
        local_now = moment.astimezone(self.config.timezone)
        start_local = (local_now - timedelta(days=days - 1)).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        start_utc = start_local.astimezone(timezone.utc)
        labels: list[str] = []
        date_keys: list[str] = []
        for offset in range(days):
            day = start_local.date() + timedelta(days=offset)
            date_keys.append(day.isoformat())
            labels.append(day.strftime("%d/%m"))
        device_keys = list(self.config.devices.keys())
        buckets: dict[str, dict[str, float]] = {
            key: {device_key: 0.0 for device_key in device_keys}
            for key in date_keys
        }
        sessions = self.db.parental_sessions_since(start_utc)
        for session in sessions:
            started = from_iso(session["started_at"])
            ended = (
                from_iso(session["ended_at"])
                if session.get("ended_at")
                else moment
            )
            if ended < start_utc:
                continue
            for key in date_keys:
                day = date.fromisoformat(key)
                day_start = datetime.combine(
                    day, time.min, tzinfo=self.config.timezone
                ).astimezone(timezone.utc)
                day_end = datetime.combine(
                    day + timedelta(days=1),
                    time.min,
                    tzinfo=self.config.timezone,
                ).astimezone(timezone.utc)
                overlap_start = max(started, day_start)
                overlap_end = min(ended, day_end, moment)
                if overlap_end > overlap_start:
                    buckets[key][session["device_key"]] += (
                        overlap_end - overlap_start
                    ).total_seconds() / 60.0
        return {
            "labels": labels,
            "datasets": [
                {
                    "key": device_key,
                    "label": self.config.devices[device_key].name,
                    "values": [
                        round(buckets[key][device_key], 1) for key in date_keys
                    ],
                }
                for device_key in device_keys
            ],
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

        previous_devices = (last_check or {}).get("devices", {})
        devices = {}
        for key, device in self.config.devices.items():
            previous = previous_devices.get(key, {})
            devices[key] = {
                "key": key,
                "name": device.name,
                "mac": device.mac_normalized,
                "connected": previous.get("connected"),
                "ip": previous.get("ip"),
                "band": previous.get("band"),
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
