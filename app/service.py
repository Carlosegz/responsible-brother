"""Lógica de negocio: detección de dispositivos, bloqueo, desbloqueo y auditoría."""

from __future__ import annotations

import json
import logging
import re
import threading
import unicodedata
from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Callable, Iterable, Optional
from uuid import uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .actors import ActorContext
from .config import AppConfig, DeviceConfig
from .db import Database
from .mac_auth import MacAuthCoordinator
from .router import RouterClient, RouterError
from .utils import ensure_utc, from_iso, normalize_mac, to_iso, utc_now

LOGGER = logging.getLogger(__name__)

SETTINGS_KEYS = (
    "automation_enabled",
    "automation_dry_run",
    "check_interval_minutes",
    "block_duration_hours",
    "target_device",
    "monitored_devices",
    "timezone",
    "mac_auth_ssid_index",
    "router_base_url",
    "router_verify_tls",
    "router_timeout_seconds",
)

# Nombres del mapa de red que identifican a la tablet cuando cambia de MAC.
MAC_CHANGE_KEYWORDS = ("ipad", "johan")
AUTO_MAC_DEVICE_KEY = "tablet"

RESTART_REQUIRED_SETTINGS = (
    "web_host",
    "web_port",
    "database_path",
    "log_path",
    "log_level",
)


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
        self._base_config = config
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
        self._settings_defaults = self._build_settings_defaults(config)
        self._initialize_devices()
        self.reload_settings()
        # Fuerza una reconciliación al arrancar para reparar el router si quedó
        # una regla parental activa de una ejecución anterior.
        self.db.set_state("parental_last_reconcile", "")

    # ------------------------------------------------------------------
    # Dispositivos en SQLite (fuente de verdad)
    # ------------------------------------------------------------------
    def _initialize_devices(self) -> None:
        """Migra config.yaml a la tabla devices la primera vez."""
        if self.db.get_state("devices_initialized") != "1":
            legacy_overrides: dict[str, str] = {}
            for row in self.db.get_device_macs():
                try:
                    legacy_overrides[row["device_key"]] = normalize_mac(row["mac"])
                except (KeyError, ValueError):
                    continue
            for key, device in self._base_config.devices.items():
                mac = legacy_overrides.get(key, device.mac_normalized)
                try:
                    self.db.seed_device(
                        device_key=key,
                        name=device.name,
                        mac=mac,
                        source="config",
                    )
                except Exception as exc:  # MAC duplicada en una migración dañada
                    LOGGER.warning(
                        "No se pudo migrar el dispositivo %s a SQLite: %s", key, exc
                    )
            self.db.set_state("devices_initialized", "1")
            LOGGER.info("Dispositivos iniciales migrados a SQLite.")

        devices = self._load_devices()
        if not devices:
            # Nunca dejar la app sin dispositivos: si la tabla quedó vacía por
            # una migración fallida, se vuelve a sembrar desde config.yaml.
            for key, device in self._base_config.devices.items():
                self.db.seed_device(
                    device_key=key,
                    name=device.name,
                    mac=device.mac_normalized,
                    source="config",
                )
            devices = self._load_devices()
        self.config = replace(self.config, devices=devices)

    def _load_devices(self) -> dict[str, DeviceConfig]:
        devices: dict[str, DeviceConfig] = {}
        for row in self.db.list_devices():
            try:
                mac = normalize_mac(row["mac"])
            except (KeyError, ValueError):
                LOGGER.warning("MAC inválida en devices: %s", row)
                continue
            devices[row["device_key"]] = DeviceConfig(
                key=row["device_key"],
                name=row["name"],
                mac=mac,
            )
        return devices

    def _replace_devices(self, devices: dict[str, DeviceConfig]) -> None:
        # Se reemplaza el diccionario completo: los hilos que estén iterando el
        # anterior conservan una vista coherente.
        self.config = replace(self.config, devices=devices)

    def device_mac(self, device_key: str) -> str:
        return self.config.devices[device_key].mac_normalized

    @staticmethod
    def _device_key_slug(name: str) -> str:
        normalized = (
            unicodedata.normalize("NFKD", name or "")
            .encode("ascii", "ignore")
            .decode("ascii")
            .lower()
        )
        slug = re.sub(r"[^a-z0-9]+", "-", normalized).strip("-")
        return (slug or "device")[:40]

    def _unique_device_key(self, name: str) -> str:
        base = self._device_key_slug(name)
        candidate = base
        suffix = 2
        while candidate in self.config.devices:
            candidate = f"{base[:36]}-{suffix}"
            suffix += 1
        return candidate

    def _serialize_device(
        self, device: DeviceConfig, connectivity: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        connection = connectivity or {}
        return {
            "key": device.key,
            "name": device.name,
            "mac": device.mac_normalized,
            "connected": connection.get("connected"),
            "ip": connection.get("ip"),
            "band": connection.get("band"),
        }

    def list_devices(self) -> list[dict[str, Any]]:
        last_check = self._last_check_devices()
        return [
            self._serialize_device(device, last_check.get(key))
            for key, device in self.config.devices.items()
        ]

    def _last_check_devices(self) -> dict[str, dict[str, Any]]:
        raw = self.db.get_state("last_check")
        if not raw:
            return {}
        try:
            payload = json.loads(raw)
        except (TypeError, ValueError):
            return {}
        devices = payload.get("devices")
        return devices if isinstance(devices, dict) else {}

    def add_device(
        self,
        actor: ActorContext,
        *,
        name: str,
        mac: str,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        moment = ensure_utc(now or self.now_utc())
        clean_name = (name or "").strip()
        if not clean_name:
            raise ValueError("El nombre del dispositivo no puede estar vacío.")
        if len(clean_name) > 60:
            raise ValueError("El nombre del dispositivo no puede superar 60 caracteres.")
        normalized = normalize_mac(mac)
        existing = self.db.get_device_by_mac(normalized)
        if existing:
            raise ValueError(
                f"Esa MAC ya está registrada como {existing['name']} "
                f"({existing['device_key']})."
            )
        key = self._unique_device_key(clean_name)
        self.db.create_device(
            device_key=key,
            name=clean_name,
            mac=normalized,
            source=actor.source,
            created_at=moment,
        )
        device = DeviceConfig(key=key, name=clean_name, mac=normalized)
        updated = dict(self.config.devices)
        updated[key] = device
        self._replace_devices(updated)
        self.db.add_event(
            event_type="device_add",
            mac=normalized,
            device_name=clean_name,
            trigger="manual",
            actor_name=actor.name,
            actor_ip=actor.ip,
            actor_mac=actor.mac,
            user_agent=actor.user_agent,
            source=actor.source,
            message=f"Dispositivo '{clean_name}' agregado con MAC {normalized}.",
            created_at=moment,
        )
        self.request_immediate_check()
        LOGGER.info(
            "Dispositivo %s (%s) agregado por %s.", clean_name, normalized, actor.name
        )
        return self._serialize_device(device)

    def update_device(
        self,
        actor: ActorContext,
        *,
        device_key: str,
        name: str,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        moment = ensure_utc(now or self.now_utc())
        device = self.config.devices.get(device_key)
        if not device:
            raise ValueError(f"Dispositivo desconocido: {device_key}")
        clean_name = (name or "").strip()
        if not clean_name:
            raise ValueError("El nombre del dispositivo no puede estar vacío.")
        if len(clean_name) > 60:
            raise ValueError("El nombre del dispositivo no puede superar 60 caracteres.")
        self.db.update_device_name(device_key, name=clean_name, updated_at=moment)
        updated = dict(self.config.devices)
        updated[device_key] = DeviceConfig(
            key=device.key, name=clean_name, mac=device.mac_normalized
        )
        self._replace_devices(updated)
        self.db.add_event(
            event_type="device_update",
            mac=device.mac_normalized,
            device_name=clean_name,
            trigger="manual",
            actor_name=actor.name,
            actor_ip=actor.ip,
            actor_mac=actor.mac,
            user_agent=actor.user_agent,
            source=actor.source,
            message=(
                f"Dispositivo '{device.name}' renombrado como '{clean_name}'."
            ),
            created_at=moment,
        )
        return self._serialize_device(updated[device_key])

    def delete_device(
        self,
        actor: ActorContext,
        *,
        device_key: str,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        moment = ensure_utc(now or self.now_utc())
        device = self.config.devices.get(device_key)
        if not device:
            raise ValueError(f"Dispositivo desconocido: {device_key}")
        if len(self.config.devices) <= 1:
            raise ValueError("Debe quedar al menos un dispositivo registrado.")
        if device_key == self.config.target_device:
            raise ValueError(
                "No puedes eliminar el dispositivo objetivo de la automatización. "
                "Cambia el objetivo en Configuración y vuelve a intentarlo."
            )
        mac = device.mac_normalized
        if any(normalize_mac(block["mac"]) == mac for block in self.db.get_active_blocks()):
            raise ValueError("El dispositivo tiene un bloqueo activo; termínalo primero.")
        rules = [
            rule
            for rule in self.db.list_parental_rules()
            if rule["device_key"] == device_key
        ]
        if rules:
            raise ValueError(
                "El dispositivo tiene reglas parentales. Elimínalas antes de borrarlo."
            )
        if device_key in self.config.monitored_devices:
            values = self._current_settings_values()
            values["monitored_devices"] = [
                key for key in values["monitored_devices"] if key != device_key
            ]
            if not values["monitored_devices"]:
                values["monitored_devices"] = [self.config.target_device]
            self._store_settings(values)
        self.db.delete_device(device_key)
        self.db.delete_device_mac(device_key)
        self.db.delete_device_suppressions(device_key)
        updated = dict(self.config.devices)
        updated.pop(device_key, None)
        self._replace_devices(updated)
        self.reload_settings()
        self.db.add_event(
            event_type="device_delete",
            mac=mac,
            device_name=device.name,
            trigger="manual",
            actor_name=actor.name,
            actor_ip=actor.ip,
            actor_mac=actor.mac,
            user_agent=actor.user_agent,
            source=actor.source,
            message=f"Dispositivo '{device.name}' eliminado del registro.",
            created_at=moment,
        )
        LOGGER.info("Dispositivo %s eliminado por %s.", device.name, actor.name)
        return {"ok": True, "device_key": device_key, "message": "Dispositivo eliminado."}

    def discover_devices(self, now: datetime | None = None) -> dict[str, Any]:
        moment = ensure_utc(now or self.now_utc())
        clients = self.router.get_clients()
        network = self.router.get_network_devices()
        by_mac: dict[str, dict[str, Any]] = {}
        for found in network:
            try:
                mac = normalize_mac(found.mac)
            except ValueError:
                continue
            by_mac[mac] = {
                "name": found.name,
                "ip": found.ip,
                "mac": mac,
                "connected": False,
                "band": None,
            }
        for client in clients:
            mac = normalize_mac(client.mac)
            item = by_mac.setdefault(
                mac,
                {
                    "name": client.ip or mac,
                    "ip": client.ip,
                    "mac": mac,
                    "connected": False,
                    "band": None,
                },
            )
            item["connected"] = bool(client.associated)
            item["band"] = client.band
            if client.ip and (item.get("ip") in (None, "", item.get("name"))):
                item["ip"] = client.ip

        added_by_mac = {
            device.mac_normalized: device for device in self.config.devices.values()
        }
        devices: list[dict[str, Any]] = []
        for item in by_mac.values():
            registered = added_by_mac.get(item["mac"])
            devices.append(
                {
                    **item,
                    "already_added": registered is not None,
                    "device_key": registered.key if registered else None,
                    "registered_name": registered.name if registered else None,
                }
            )
        connected = sorted(
            [item for item in devices if item["connected"]],
            key=lambda item: (item["name"] or "").lower(),
        )
        network_only = sorted(
            [item for item in devices if not item["connected"]],
            key=lambda item: (item["name"] or "").lower(),
        )
        return {
            "checked_at": to_iso(moment),
            "connected": connected,
            "network": network_only,
            "devices": devices,
        }

    # ------------------------------------------------------------------
    # Configuración interactiva (SQLite sobre config.yaml)
    # ------------------------------------------------------------------
    @staticmethod
    def _build_settings_defaults(config: AppConfig) -> dict[str, Any]:
        return {
            "automation_enabled": config.automation_enabled,
            "automation_dry_run": config.automation_dry_run,
            "check_interval_minutes": config.check_interval_minutes,
            "block_duration_hours": config.block_duration_hours,
            "target_device": config.target_device,
            "monitored_devices": list(config.monitored_devices),
            "timezone": config.timezone_name,
            "mac_auth_ssid_index": config.mac_auth_ssid_index,
            "router_base_url": config.router_base_url,
            "router_verify_tls": config.router_verify_tls,
            "router_timeout_seconds": config.router_timeout_seconds,
        }

    @staticmethod
    def _coerce_bool(value: Any, name: str) -> bool:
        if isinstance(value, bool):
            return value
        if isinstance(value, (int, float)):
            return bool(value)
        text = str(value).strip().lower()
        if text in {"1", "true", "yes", "si", "sí", "on"}:
            return True
        if text in {"0", "false", "no", "off", ""}:
            return False
        raise ValueError(f"El valor de {name} debe ser booleano.")

    @staticmethod
    def _coerce_int(value: Any, name: str, minimum: int, maximum: int) -> int:
        if isinstance(value, bool):
            raise ValueError(f"El valor de {name} debe ser un entero.")
        try:
            result = int(value)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"El valor de {name} debe ser un entero.") from exc
        if result < minimum or result > maximum:
            raise ValueError(
                f"El valor de {name} debe estar entre {minimum} y {maximum}."
            )
        return result

    @staticmethod
    def _coerce_float(
        value: Any, name: str, minimum: float, maximum: float
    ) -> float:
        if isinstance(value, bool):
            raise ValueError(f"El valor de {name} debe ser numérico.")
        try:
            result = float(value)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"El valor de {name} debe ser numérico.") from exc
        if result < minimum or result > maximum:
            raise ValueError(
                f"El valor de {name} debe estar entre {minimum:g} y {maximum:g}."
            )
        return result

    def _normalize_settings(
        self,
        raw: dict[str, Any],
        *,
        fallback: bool = False,
        base: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        values = dict(base) if base is not None else dict(self._current_settings_values())
        if isinstance(values.get("monitored_devices"), (list, tuple)):
            values["monitored_devices"] = list(values["monitored_devices"])
        for key, value in raw.items():
            if key not in SETTINGS_KEYS:
                if fallback:
                    LOGGER.warning("Configuración desconocida ignorada: %s", key)
                    continue
                raise ValueError(f"Configuración desconocida: {key}")
            try:
                if key in {"automation_enabled", "automation_dry_run", "router_verify_tls"}:
                    values[key] = self._coerce_bool(value, key)
                elif key == "check_interval_minutes":
                    values[key] = self._coerce_int(value, key, 1, 1440)
                elif key == "mac_auth_ssid_index":
                    values[key] = self._coerce_int(value, key, 0, 3)
                elif key == "block_duration_hours":
                    values[key] = self._coerce_float(value, key, 0.1, 168.0)
                elif key == "router_timeout_seconds":
                    values[key] = self._coerce_float(value, key, 5.0, 120.0)
                elif key == "monitored_devices":
                    if isinstance(value, str):
                        items = [item.strip() for item in value.split(",")]
                    elif isinstance(value, (list, tuple, set)):
                        items = [str(item).strip() for item in value]
                    else:
                        raise ValueError(
                            "monitored_devices debe ser una lista de dispositivos."
                        )
                    values[key] = [item for item in items if item]
                else:
                    values[key] = str(value).strip()
            except ValueError:
                if fallback:
                    LOGGER.warning(
                        "Valor inválido en settings para %s=%r; se usa el valor actual.",
                        key,
                        value,
                    )
                    continue
                raise

        if not isinstance(values.get("monitored_devices"), list):
            values["monitored_devices"] = list(self.config.monitored_devices)
        # Deduplicar y validar contra la tabla de dispositivos.
        valid_monitored: list[str] = []
        invalid_monitored: list[str] = []
        for key in values["monitored_devices"]:
            if key in self.config.devices:
                if key not in valid_monitored:
                    valid_monitored.append(key)
            elif key not in invalid_monitored:
                invalid_monitored.append(key)
        if invalid_monitored and not fallback:
            raise ValueError(
                "Dispositivos monitoreados desconocidos: "
                + ", ".join(invalid_monitored)
            )
        target = values.get("target_device")
        if target not in self.config.devices:
            if not fallback:
                raise ValueError("Selecciona un dispositivo objetivo válido.")
            target = (
                self.config.target_device
                if self.config.target_device in self.config.devices
                else next(iter(self.config.devices))
            )
        values["target_device"] = target
        if target not in valid_monitored:
            valid_monitored.append(target)
        if not valid_monitored:
            valid_monitored = [target]
        values["monitored_devices"] = valid_monitored

        tz_name = str(values.get("timezone") or "").strip()
        try:
            ZoneInfo(tz_name)
        except (ZoneInfoNotFoundError, ValueError):
            if fallback:
                LOGGER.warning("Zona horaria inválida en settings: %r", tz_name)
                tz_name = self.config.timezone_name
                values["timezone"] = tz_name
            else:
                raise ValueError(
                    f"Zona horaria inválida: {tz_name!r}. "
                    "Instala 'tzdata' si estás en Windows."
                )

        base_url = str(values.get("router_base_url") or "").strip().rstrip("/")
        if not base_url.startswith(("https://", "http://")):
            if fallback:
                base_url = self.config.router_base_url
                values["router_base_url"] = base_url
            else:
                raise ValueError("router_base_url debe iniciar con https:// o http://.")
        else:
            values["router_base_url"] = base_url
        return values

    def _current_settings_values(self) -> dict[str, Any]:
        return {
            "automation_enabled": self.config.automation_enabled,
            "automation_dry_run": self.config.automation_dry_run,
            "check_interval_minutes": self.config.check_interval_minutes,
            "block_duration_hours": self.config.block_duration_hours,
            "target_device": self.config.target_device,
            "monitored_devices": list(self.config.monitored_devices),
            "timezone": self.config.timezone_name,
            "mac_auth_ssid_index": self.config.mac_auth_ssid_index,
            "router_base_url": self.config.router_base_url,
            "router_verify_tls": self.config.router_verify_tls,
            "router_timeout_seconds": self.config.router_timeout_seconds,
        }

    @staticmethod
    def _settings_storage(values: dict[str, Any]) -> dict[str, str]:
        stored: dict[str, str] = {}
        for key in SETTINGS_KEYS:
            value = values.get(key)
            if isinstance(value, bool):
                stored[key] = "1" if value else "0"
            elif isinstance(value, (list, tuple)):
                stored[key] = json.dumps(list(value), ensure_ascii=False)
            else:
                stored[key] = str(value)
        return stored

    def _store_settings(self, values: dict[str, Any]) -> None:
        self.db.set_settings(self._settings_storage(values))

    def reload_settings(self) -> None:
        """Recarga los overrides de SQLite y reconfigura los servicios vivos."""
        stored = self.db.get_settings()
        raw: dict[str, Any] = {}
        for key in SETTINGS_KEYS:
            if key not in stored:
                continue
            value = stored[key]
            if key == "monitored_devices":
                try:
                    raw[key] = json.loads(value)
                except (TypeError, ValueError):
                    raw[key] = []
            else:
                raw[key] = value
        values = self._normalize_settings(
            raw, fallback=True, base=self._settings_defaults
        )
        try:
            tz = ZoneInfo(values["timezone"])
        except (ZoneInfoNotFoundError, ValueError):
            tz = self._base_config.timezone
            values["timezone"] = self._base_config.timezone_name
        previous = self.config
        self.config = replace(
            self.config,
            automation_enabled=values["automation_enabled"],
            automation_dry_run=values["automation_dry_run"],
            check_interval_minutes=values["check_interval_minutes"],
            block_duration_hours=values["block_duration_hours"],
            target_device=values["target_device"],
            monitored_devices=tuple(values["monitored_devices"]),
            timezone_name=values["timezone"],
            timezone=tz,
            mac_auth_ssid_index=values["mac_auth_ssid_index"],
            router_base_url=values["router_base_url"],
            router_verify_tls=values["router_verify_tls"],
            router_timeout_seconds=values["router_timeout_seconds"],
        )
        self.mac_auth.ssid_index = self.config.mac_auth_ssid_index
        configure = getattr(self.router, "configure", None)
        if callable(configure):
            try:
                configure(
                    base_url=self.config.router_base_url,
                    verify_tls=self.config.router_verify_tls,
                    timeout=self.config.router_timeout_seconds,
                )
            except Exception:
                LOGGER.exception("No se pudo reconfigurar el cliente del router.")
        if (
            previous.check_interval_minutes != self.config.check_interval_minutes
            or previous.automation_enabled != self.config.automation_enabled
        ):
            LOGGER.info(
                "Configuración recargada: automatización=%s, intervalo=%s min.",
                self.config.automation_enabled,
                self.config.check_interval_minutes,
            )

    def get_settings_payload(self) -> dict[str, Any]:
        stored = self.db.get_settings()
        readonly = {
            "web_host": self._base_config.web_host,
            "web_port": self._base_config.web_port,
            "database_path": str(self._base_config.db_path),
            "log_path": str(self._base_config.log_path),
            "log_level": self._base_config.log_level,
            "dashboard_pin_enabled": bool(self._base_config.dashboard_pin),
            "router_password_configured": bool(self._base_config.router_password),
        }
        return {
            "values": self._current_settings_values(),
            "defaults": {
                **self._settings_defaults,
                "monitored_devices": list(self._settings_defaults["monitored_devices"]),
            },
            "overrides": sorted(key for key in stored if key in SETTINGS_KEYS),
            "editable_keys": list(SETTINGS_KEYS),
            "readonly": readonly,
            "restart_required": {
                key: readonly[key] for key in RESTART_REQUIRED_SETTINGS
            },
            "devices": self.list_devices(),
            "meta": {
                "config_path": str(self._base_config.base_dir / "config.yaml"),
                "timezone": self.config.timezone_name,
                "using_sqlite_overrides": bool(
                    [key for key in stored if key in SETTINGS_KEYS]
                ),
            },
        }

    def update_settings(
        self,
        actor: ActorContext,
        changes: dict[str, Any],
        *,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        moment = ensure_utc(now or self.now_utc())
        allowed = set(SETTINGS_KEYS)
        unknown = sorted(set(changes) - allowed)
        if unknown:
            raise ValueError(
                "Configuración desconocida o de solo lectura: " + ", ".join(unknown)
            )
        merged = {**self._current_settings_values(), **changes}
        values = self._normalize_settings(merged)

        requested_ssid = int(values["mac_auth_ssid_index"])
        if requested_ssid != self.config.mac_auth_ssid_index:
            if (
                self.mac_auth.managed_macs()
                or self.db.get_active_blocks()
                or self._parental_desired_macs(moment)
            ):
                raise ValueError(
                    "No se puede cambiar mac_auth.ssid_index mientras haya "
                    "bloqueos o reglas parentales activas. Termínalos primero."
                )

        changed = [
            key
            for key in SETTINGS_KEYS
            if self._current_settings_values().get(key) != values.get(key)
        ]
        self._store_settings(values)
        self.reload_settings()
        self.request_immediate_check()
        self.db.add_event(
            event_type="settings_change",
            trigger="manual",
            actor_name=actor.name,
            actor_ip=actor.ip,
            actor_mac=actor.mac,
            user_agent=actor.user_agent,
            source=actor.source,
            message=(
                "Configuración actualizada: "
                + (", ".join(changed) if changed else "sin cambios efectivos")
                + "."
            ),
            created_at=moment,
        )
        LOGGER.info(
            "Configuración actualizada por %s: %s.",
            actor.name,
            ", ".join(changed) if changed else "sin cambios",
        )
        return {
            "ok": True,
            "changed": changed,
            "settings": self.get_settings_payload(),
            "message": (
                "Configuración guardada y aplicada."
                if changed
                else "Configuración guardada; no hubo cambios efectivos."
            ),
        }

    def reset_settings(
        self, actor: ActorContext, *, now: datetime | None = None
    ) -> dict[str, Any]:
        """Descarta los overrides de SQLite y vuelve a config.yaml."""
        moment = ensure_utc(now or self.now_utc())
        self.db.clear_settings()
        self.reload_settings()
        self.request_immediate_check()
        self.db.add_event(
            event_type="settings_change",
            trigger="manual",
            actor_name=actor.name,
            actor_ip=actor.ip,
            actor_mac=actor.mac,
            user_agent=actor.user_agent,
            source=actor.source,
            message="Configuración restablecida desde config.yaml.",
            created_at=moment,
        )
        LOGGER.info("Configuración restablecida desde config.yaml por %s.", actor.name)
        return {
            "ok": True,
            "settings": self.get_settings_payload(),
            "message": "Configuración restablecida desde config.yaml.",
        }

    def request_immediate_check(self) -> None:
        self.db.set_state("check_requested", "1")

    def consume_immediate_check(self) -> bool:
        if self.db.get_state("check_requested") == "1":
            self.db.set_state("check_requested", "")
            return True
        return False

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

    def _active_parental_rules_by_mac(
        self, moment: datetime
    ) -> dict[str, list[dict[str, Any]]]:
        by_mac: dict[str, list[dict[str, Any]]] = {}
        for rule in self._active_parental_rules(moment):
            device = self.config.devices.get(rule["device_key"])
            if device is None:
                continue
            by_mac.setdefault(device.mac_normalized, []).append(rule)
        return by_mac

    def _parental_unblock_denied_message(
        self, rules: Iterable[dict[str, Any]]
    ) -> str:
        items = list(rules)
        names = ", ".join(f"'{rule['name']}'" for rule in items)
        if len(items) == 1:
            subject = f"la regla parental {names} sigue activa"
        else:
            subject = f"las reglas parentales {names} siguen activas"
        windows = ", ".join(
            f"{self._format_minute(int(rule['start_minute']))}–"
            f"{self._format_minute(int(rule['end_minute']))}"
            for rule in items
        )
        return (
            "Desbloqueo denegado: el bloqueo programado terminó, pero "
            f"{subject} ({windows}). La MAC permanece en la lista Deny y "
            "el dispositivo continúa bloqueado."
        )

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

    @staticmethod
    def _emit_progress(
        progress: Callable[[dict[str, Any]], None] | None,
        percent: int,
        message: str,
        **extra: Any,
    ) -> None:
        if progress is None:
            return
        try:
            progress(
                {
                    "percent": max(0, min(100, int(percent))),
                    "message": message,
                    **extra,
                }
            )
        except Exception:
            LOGGER.exception("El callback de progreso del desbloqueo falló.")

    def _record_unblock_error(
        self,
        blocks: Iterable[dict[str, Any]],
        *,
        moment: datetime,
        trigger: str,
        source: str,
        error: Exception,
        actor: ActorContext | None = None,
        detail: str = "",
    ) -> None:
        """Registra un evento de error cuando el router no confirma el desbloqueo."""
        message = "No se confirmó el desbloqueo en el router."
        if detail:
            message += f" {detail}"
        message += f" Detalle: {error}"
        items = list(blocks)
        if not items:
            items = [{}]
        for block in items:
            self.db.add_event(
                event_type="unblock_error",
                block_id=int(block["id"]) if block.get("id") is not None else None,
                mac=block.get("mac"),
                device_name=block.get("device_name"),
                trigger=trigger,
                actor_name=actor.name if actor else "sistema",
                actor_ip=actor.ip if actor else None,
                actor_mac=actor.mac if actor else None,
                user_agent=actor.user_agent if actor else None,
                source=source,
                message=message,
                created_at=moment,
            )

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

        parental_by_mac = self._active_parental_rules_by_mac(moment)

        if dry_run:
            preview = []
            for block in expired_blocks:
                rules = parental_by_mac.get(normalize_mac(block["mac"]), [])
                preview.append(
                    {
                        "block_id": block["id"],
                        "mac": block["mac"],
                        "device_name": block.get("device_name"),
                        "would_unblock": True,
                        "still_blocked_by_parental": bool(rules),
                        "parental_rule_names": [rule["name"] for rule in rules],
                        "planned_end_at": block["planned_end_at"],
                    }
                )
            return preview

        expired_ids = {int(block["id"]) for block in expired_blocks}
        try:
            self._reconcile_mac_auth(
                moment,
                reason="expiración de bloqueo",
                exclude_block_ids=expired_ids,
            )
        except RouterError as exc:
            detail = "El bloqueo sigue activo y se reintentará en el próximo chequeo."
            self._set_error(
                "No se pudo levantar automáticamente el bloqueo: "
                f"{exc}. {detail}",
                moment,
            )
            self._record_unblock_error(
                expired_blocks,
                moment=moment,
                trigger="auto_expiry",
                source="scheduler",
                error=exc,
                detail=detail,
            )
            raise

        results: list[dict[str, Any]] = []
        for block in expired_blocks:
            block_id = int(block["id"])
            block_mac = normalize_mac(block["mac"])
            parental_rules = parental_by_mac.get(block_mac, [])
            self.db.end_block(
                block_id,
                ended_at=moment,
                reason="auto_expiry",
                details="Bloqueo finalizado en su hora programada.",
            )
            self.db.add_event(
                event_type="unblock",
                block_id=block_id,
                mac=block["mac"],
                device_name=block.get("device_name"),
                trigger="auto_expiry",
                actor_name="sistema",
                source="scheduler",
                message="Bloqueo finalizado al cumplirse su hora de desbloqueo.",
                created_at=moment,
            )
            if parental_rules:
                self.db.add_event(
                    event_type="unblock_denied",
                    block_id=block_id,
                    mac=block["mac"],
                    device_name=block.get("device_name"),
                    trigger="parental_rule",
                    actor_name="sistema",
                    source="scheduler",
                    message=self._parental_unblock_denied_message(parental_rules),
                    created_at=moment,
                )
                LOGGER.info(
                    "Desbloqueo denegado para %s: regla(s) parental(es) %s.",
                    block.get("device_name") or block_mac,
                    ", ".join(rule["name"] for rule in parental_rules),
                )
            results.append(
                {
                    "block_id": block_id,
                    "mac": block["mac"],
                    "device_name": block.get("device_name"),
                    "unblocked": True,
                    "still_blocked_by_parental": bool(parental_rules),
                    "parental_rule_names": [
                        rule["name"] for rule in parental_rules
                    ],
                    "at": to_iso(moment),
                }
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
        # Evita re-bloquear de inmediato solo si el bloqueo era del objetivo
        # automático. Un bloqueo de otro dispositivo no debe frenar al objetivo.
        target_mac = self.config.target.mac_normalized
        if any(normalize_mac(block["mac"]) == target_mac for block in expired_blocks):
            self._set_autoblock_cooldown(moment)
        LOGGER.info(
            "Bloqueos expirados: %s.", ", ".join(str(b["id"]) for b in expired_blocks)
        )
        return results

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
    def _disconnected_monitored_companions(
        self,
        block: Optional[dict[str, Any]],
        devices: dict[str, dict[str, Any]],
    ) -> list[str]:
        """Monitoreados distintos del objetivo que ya no están conectados.

        Solo invalida bloqueos automáticos creados cuando todos los
        monitoreados estaban conectados. Un bloqueo manual debe conservarse
        hasta su hora de fin, aunque la tablet se desconecte.
        """
        if not block or block.get("trigger") != "auto":
            return []
        disconnected: list[str] = []
        for key in self.config.monitored_devices:
            if key == self.config.target_device:
                continue
            state = devices.get(key) or {}
            if not state.get("connected"):
                disconnected.append(key)
        return disconnected

    def _release_auto_block_on_monitored_disconnect(
        self,
        block: dict[str, Any],
        disconnected_keys: list[str],
        devices: dict[str, dict[str, Any]],
        both_connected: bool,
        *,
        moment: datetime,
        dry_run: bool,
    ) -> Optional[CheckResult]:
        """Levanta un bloqueo automático si ya no se cumple su disparador."""
        if not disconnected_keys:
            return None
        block_id = int(block["id"])
        target_name = block.get("device_name") or block["mac"]
        names = " y ".join(
            self.config.devices[key].name
            for key in disconnected_keys
            if key in self.config.devices
        )
        verb = "se desconectó" if len(disconnected_keys) == 1 else "se desconectaron"
        reason_text = f"{names} {verb}"

        if dry_run:
            return CheckResult(
                checked_at=moment,
                both_connected=both_connected,
                devices=devices,
                action="dry_run_unblock",
                message=(
                    f"{reason_text}: se levantaría el bloqueo automático de "
                    f"{target_name}."
                ),
                block_id=block_id,
            )

        try:
            self._reconcile_mac_auth(
                moment,
                reason="desconexión de dispositivo monitoreado",
                exclude_block_ids={block_id},
            )
        except RouterError as exc:
            detail = (
                "El bloqueo automático sigue activo y se reintentará en el "
                "próximo chequeo."
            )
            self._set_error(
                "No se pudo levantar automáticamente el bloqueo por "
                f"desconexión: {exc}. {detail}",
                moment,
            )
            self._record_unblock_error(
                [block],
                moment=moment,
                trigger="auto_monitored_disconnect",
                source="scheduler",
                error=exc,
                detail=detail,
            )
            return CheckResult(
                checked_at=moment,
                both_connected=both_connected,
                devices=devices,
                action="error",
                message="No se pudo levantar el bloqueo automático por desconexión.",
                block_id=block_id,
                error=str(exc),
            )

        parental_rules = self._active_parental_rules_by_mac(moment).get(
            normalize_mac(block["mac"]), []
        )
        self.db.end_block(
            block_id,
            ended_at=moment,
            reason="auto_monitored_disconnect",
            details=f"Bloqueo automático levantado porque {reason_text}.",
        )
        self.db.add_event(
            event_type="unblock",
            block_id=block_id,
            mac=block["mac"],
            device_name=block.get("device_name"),
            trigger="auto_monitored_disconnect",
            actor_name="sistema",
            source="scheduler",
            message=(
                f"Bloqueo automático levantado porque {reason_text}. "
                "La regla de ambos dispositivos conectados ya no se cumple."
            ),
            created_at=moment,
        )
        if parental_rules:
            self.db.add_event(
                event_type="unblock_denied",
                block_id=block_id,
                mac=block["mac"],
                device_name=block.get("device_name"),
                trigger="parental_rule",
                actor_name="sistema",
                source="scheduler",
                message=self._parental_unblock_denied_message(parental_rules),
                created_at=moment,
            )
        self._set_autoblock_cooldown(moment)
        message = (
            f"Se levantó el bloqueo automático de {target_name} porque "
            f"{reason_text}. No se vuelve a bloquear en este mismo ciclo."
        )
        if parental_rules:
            message += f" {target_name} sigue bloqueado por una regla parental."
        LOGGER.info(
            "Bloqueo automático %s levantado: %s.", block_id, reason_text
        )
        return CheckResult(
            checked_at=moment,
            both_connected=both_connected,
            devices=devices,
            action="unblocked_monitored_disconnect",
            message=message,
            block_id=block_id,
        )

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
                message="La automatización está deshabilitada en la configuración.",
            )
            self._set_last_check(result)
            return result.to_dict()

        use_dry_run = (
            self.config.automation_dry_run if dry_run is None else bool(dry_run)
        )

        just_unblocked = False
        expired: list[dict[str, Any]] = []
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

        self._sync_tablet_mac(clients, moment=moment, dry_run=use_dry_run)

        target_mac = self.config.target.mac_normalized
        active_blocks = self.db.get_active_blocks()
        active_target = next(
            (
                block
                for block in active_blocks
                if normalize_mac(block["mac"]) == target_mac
            ),
            None,
        )
        suppression = self.db.get_active_suppression(
            moment, device_key=self.config.target_device
        )

        devices, both_connected = self._build_device_states(clients)
        disconnected_monitored = self._disconnected_monitored_companions(
            active_target, devices
        )
        if disconnected_monitored:
            auto_unblock = self._release_auto_block_on_monitored_disconnect(
                active_target,
                disconnected_monitored,
                devices,
                both_connected,
                moment=moment,
                dry_run=use_dry_run,
            )
            if auto_unblock is not None:
                self._set_last_check(auto_unblock)
                return auto_unblock.to_dict()

        denied_expirations = [
            item for item in expired if item.get("still_blocked_by_parental")
        ]

        if just_unblocked:
            if denied_expirations:
                names = ", ".join(
                    str(item.get("device_name") or item["mac"])
                    for item in denied_expirations
                )
                verb = (
                    "sigue bloqueado"
                    if len(denied_expirations) == 1
                    else "siguen bloqueados"
                )
                message = (
                    f"El bloqueo programado terminó, pero {names} {verb} por "
                    "reglas parentales. Se registró 'Desbloqueo denegado'. "
                    "No se vuelve a bloquear en este mismo ciclo."
                )
            else:
                message = (
                    "Se levantó el bloqueo programado. "
                    "No se vuelve a bloquear en este mismo ciclo."
                )
            result = CheckResult(
                checked_at=moment,
                both_connected=both_connected,
                devices=devices,
                action="just_unblocked",
                message=message,
            )
            self._set_last_check(result)
            return result.to_dict()

        if active_target:
            message = (
                f"Ya existe un bloqueo activo para {self.config.target.name}; "
                "se espera su expiración."
            )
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
                block_id=int(active_target["id"]),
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
    def _resolve_device_keys(
        self, device_keys: Iterable[str] | None
    ) -> list[str]:
        if device_keys is None:
            return [self.config.target_device]
        if isinstance(device_keys, str):
            candidates: Iterable[str] = [device_keys]
        else:
            candidates = device_keys
        result: list[str] = []
        for raw_key in candidates:
            key = str(raw_key or "").strip()
            if not key:
                continue
            if key not in self.config.devices:
                raise ValueError(f"Dispositivo desconocido: {key}")
            if key not in result:
                result.append(key)
        if not result:
            raise ValueError("Selecciona al menos un dispositivo.")
        return result

    def _active_block_for_mac(
        self, active_blocks: list[dict[str, Any]], mac: str
    ) -> Optional[dict[str, Any]]:
        normalized = normalize_mac(mac)
        for block in active_blocks:
            if normalize_mac(block["mac"]) == normalized:
                return block
        return None

    def manual_block(
        self,
        actor: ActorContext,
        reason: str | None = None,
        *,
        duration_minutes: int | None = None,
        until_end_of_day: bool = False,
        device_keys: Iterable[str] | None = None,
        require_both_connected: bool = False,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        moment = ensure_utc(now or self.now_utc())
        self._validate_manual_duration(duration_minutes, until_end_of_day)
        keys = self._resolve_device_keys(device_keys)

        if require_both_connected:
            _, both_connected = self.get_connected_devices()
            if not both_connected:
                raise ValueError(
                    "Los dispositivos monitoreados no están conectados todos en "
                    "este momento. El bloqueo manual con esa validación solo se "
                    "permite cuando el objetivo y los monitoreados están activos."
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

        active_blocks = self.db.get_active_blocks()
        skipped: list[dict[str, Any]] = []
        pending: list[DeviceConfig] = []
        for key in keys:
            device = self.config.devices[key]
            active = self._active_block_for_mac(active_blocks, device.mac_normalized)
            if active:
                skipped.append(
                    {
                        "key": key,
                        "name": device.name,
                        "block_id": int(active["id"]),
                    }
                )
            else:
                pending.append(device)

        if not pending:
            first = skipped[0]
            return {
                "ok": True,
                "already_active": True,
                "block_id": first["block_id"],
                "block_ids": [item["block_id"] for item in skipped],
                "devices": skipped,
                "skipped_active": skipped,
                "planned_end_local": self.format_local(planned_end),
                "duration_label": duration_label,
                "message": "Los dispositivos seleccionados ya tienen un bloqueo activo.",
            }

        desired = self._desired_macs(moment) | {
            device.mac_normalized for device in pending
        }
        router_result = self.mac_auth.reconcile(
            desired,
            reason="bloqueo manual",
            now=moment,
        )
        created: list[dict[str, Any]] = []
        try:
            for device in pending:
                block_id = self.db.create_block(
                    mac=device.mac_normalized,
                    device_name=device.name,
                    started_at=moment,
                    planned_end_at=planned_end,
                    trigger="manual",
                    router_rule_name=f"MAC_AUTH_SSID{self.config.mac_auth_ssid_index}",
                    router_state=json.dumps(router_result, ensure_ascii=False),
                    details=f"{actor.as_details()}; duración={duration_label}",
                )
                created.append(
                    {"key": device.key, "name": device.name, "block_id": block_id}
                )
                base_message = reason or "Bloqueo manual solicitado."
                self.db.add_event(
                    event_type="block",
                    block_id=block_id,
                    mac=device.mac_normalized,
                    device_name=device.name,
                    trigger="manual",
                    actor_name=actor.name,
                    actor_ip=actor.ip,
                    actor_mac=actor.mac,
                    user_agent=actor.user_agent,
                    source=actor.source,
                    message=f"{base_message} ({duration_label})",
                    created_at=moment,
                )
        except Exception:
            for item in created:
                self.db.end_block(
                    int(item["block_id"]),
                    ended_at=moment,
                    reason="db_error",
                    details="Revertido por fallo de base de datos.",
                )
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
        names = ", ".join(item["name"] for item in created)
        message = f"{names} bloqueado(s) {duration_label}."
        if skipped:
            message += " " + ", ".join(
                f"{item['name']} ya estaba bloqueado" for item in skipped
            ) + "."
        LOGGER.info(
            "Bloqueo manual creado por %s para %s (%s).",
            actor.name,
            names,
            duration_label,
        )
        return {
            "ok": True,
            "already_active": False,
            "block_id": created[0]["block_id"],
            "block_ids": [item["block_id"] for item in created],
            "devices": created,
            "skipped_active": skipped,
            "planned_end_local": self.format_local(planned_end),
            "duration_label": duration_label,
            "message": message,
        }

    def unblock_for_day(
        self,
        actor: ActorContext,
        reason: str | None = None,
        *,
        duration_minutes: int | None = None,
        until_end_of_day: bool = False,
        device_keys: Iterable[str] | None = None,
        now: datetime | None = None,
        progress: Callable[[dict[str, Any]], None] | None = None,
    ) -> dict[str, Any]:
        """Levanta bloqueos, verifica ambas bandas y aplica una supresión.

        Sin device_keys levanta todos los bloqueos activos; si no hay ninguno,
        usa el dispositivo objetivo de la automatización.
        """
        moment = ensure_utc(now or self.now_utc())
        self._validate_manual_duration(duration_minutes, until_end_of_day)
        self._emit_progress(
            progress,
            2,
            "Validando bloqueos activos y supresiones…",
            phase="preparando",
        )
        local_date = self.local_now(moment).date().isoformat()
        active_blocks = self.db.get_active_blocks()
        active_by_mac: dict[str, dict[str, Any]] = {}
        for block in active_blocks:
            active_by_mac.setdefault(normalize_mac(block["mac"]), block)

        if device_keys is None:
            keys = [
                key
                for key, device in self.config.devices.items()
                if device.mac_normalized in active_by_mac
            ]
            if not keys:
                keys = [self.config.target_device]
        else:
            keys = self._resolve_device_keys(device_keys)

        if until_end_of_day or duration_minutes is None:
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

        selected_blocks = [
            active_by_mac[self.config.devices[key].mac_normalized]
            for key in keys
            if self.config.devices[key].mac_normalized in active_by_mac
        ]
        selected_ids = {int(block["id"]) for block in selected_blocks}
        desired_without = self._desired_macs(
            moment, exclude_block_ids=selected_ids
        )
        parental_by_key = {
            key: self.config.devices[key].mac_normalized in desired_without
            for key in keys
        }
        self._emit_progress(
            progress,
            6,
            "Aplicando el desbloqueo y verificando 2.4 GHz y 5 GHz…",
            phase="desbloqueando",
        )
        try:
            verification = self.mac_auth.reconcile(
                desired_without,
                reason="desbloqueo manual",
                now=moment,
                progress=progress,
            )
        except RouterError as exc:
            detail = (
                "El bloqueo sigue activo y no se creó la supresión. "
                "Revisa la lista Deny del router."
            )
            message = f"No se pudo levantar el bloqueo manualmente: {exc}"
            self._set_error(f"{message} {detail}", moment)
            self._record_unblock_error(
                selected_blocks,
                moment=moment,
                trigger="manual",
                source=actor.source,
                error=exc,
                actor=actor,
                detail=detail,
            )
            self._emit_progress(
                progress,
                100,
                message,
                phase="error",
                band=getattr(exc, "band", None),
                band_state="error",
                error=message,
            )
            raise

        self._emit_progress(
            progress,
            93,
            "Guardando el fin del bloqueo, la supresión y la auditoría…",
            phase="guardando",
        )

        ended_ids: list[int] = []
        for block in selected_blocks:
            block_id = int(block["id"])
            self.db.end_block(
                block_id,
                ended_at=moment,
                reason="manual",
                details=f"{actor.as_details()}; desbloqueo {duration_label}",
            )
            ended_ids.append(block_id)
            message = reason or f"Bloqueo levantado manualmente {duration_label}."
            if parental_by_key.get(self._device_key_for_mac(block["mac"])):
                message += " Una regla parental sigue bloqueando este dispositivo."
            self.db.add_event(
                event_type="unblock",
                block_id=block_id,
                mac=block["mac"],
                device_name=block.get("device_name"),
                trigger="manual",
                actor_name=actor.name,
                actor_ip=actor.ip,
                actor_mac=actor.mac,
                user_agent=actor.user_agent,
                source=actor.source,
                message=message,
                created_at=moment,
            )

        for key in keys:
            device = self.config.devices[key]
            if device.mac_normalized in active_by_mac:
                continue
            self.db.add_event(
                event_type="manual_skip",
                mac=device.mac_normalized,
                device_name=device.name,
                trigger="manual",
                actor_name=actor.name,
                actor_ip=actor.ip,
                actor_mac=actor.mac,
                user_agent=actor.user_agent,
                source=actor.source,
                message=(
                    reason
                    or "No había bloqueo activo; se pausa la automatización "
                    f"{duration_label} para este dispositivo."
                ),
                created_at=moment,
            )

        for key in keys:
            self.db.create_suppression(
                device_key=key,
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

        parental_still = any(parental_by_key.values())
        names = ", ".join(self.config.devices[key].name for key in keys)
        message = (
            f"Desbloqueo {duration_label} aplicado a {names}. "
            "La automatización se reanudará al terminar ese plazo."
        )
        if parental_still:
            message += " Algún dispositivo sigue bloqueado por una regla parental."
        LOGGER.info(
            "Desbloqueo manual por %s para %s; supresión %s hasta %s.",
            actor.name,
            names,
            duration_label,
            self.format_local(suppression_until),
        )
        self._emit_progress(
            progress,
            100,
            "Desbloqueo completado y verificado en 2.4 GHz y 5 GHz.",
            phase="completado",
            band_state="verified",
        )
        return {
            "ok": True,
            "event_type": "unblock" if ended_ids else "manual_skip",
            "block_id": ended_ids[0] if ended_ids else None,
            "block_ids": ended_ids,
            "device_keys": keys,
            "suppression_mode": suppression_mode,
            "duration_label": duration_label,
            "suppressed_until_local": self.format_local(suppression_until),
            "parental_still_blocking": parental_still,
            "parental_by_device": parental_by_key,
            "verified": True,
            "bands_verified": ["2.4G", "5G"],
            "verification": verification,
            "message": message,
        }

    def _device_key_for_mac(self, mac: str) -> str | None:
        normalized = normalize_mac(mac)
        for key, device in self.config.devices.items():
            if device.mac_normalized == normalized:
                return key
        return None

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
            try:
                self.mac_auth.reconcile(
                    desired_without_block,
                    reason="bloqueo terminado manualmente",
                    now=moment,
                )
            except RouterError as exc:
                detail = (
                    "El bloqueo sigue activo porque el router no confirmó el "
                    "desbloqueo en ambas bandas."
                )
                message = f"No se pudo terminar el bloqueo: {exc}"
                self._set_error(f"{message} {detail}", moment)
                self._record_unblock_error(
                    [active],
                    moment=moment,
                    trigger="edited_now",
                    source=actor.source,
                    error=exc,
                    actor=actor,
                    detail=detail,
                )
                raise
            self.db.end_block(
                active_id,
                ended_at=moment,
                reason="edited_now",
                details=f"{actor.as_details()}; terminado ahora",
            )
            cooldown_until = (
                self._set_autoblock_cooldown(moment)
                if target_mac == self.config.target.mac_normalized
                else None
            )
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
    # Descubrimiento y cambio de MAC por dispositivo
    # ------------------------------------------------------------------
    @staticmethod
    def _matches_mac_change_keyword(name: str) -> bool:
        lowered = (name or "").lower()
        return any(keyword in lowered for keyword in MAC_CHANGE_KEYWORDS)

    def _sync_tablet_mac(
        self,
        clients: list[Any],
        *,
        moment: datetime,
        dry_run: bool,
    ) -> Optional[dict[str, Any]]:
        """Actualiza la MAC de la tablet al detectar su nuevo equipo conectado.

        Solo actúa si la MAC actual de la tablet no está asociada y hay
        exactamente un equipo conectado cuyo nombre contenga ``ipad`` o
        ``johan``. Si hay varios candidatos no se cambia nada para evitar
        reasignar la tablet al dispositivo equivocado.
        """
        device = self.config.devices.get(AUTO_MAC_DEVICE_KEY)
        if device is None:
            return None
        current_mac = device.mac_normalized
        connected_macs: set[str] = set()
        for client in clients:
            if not getattr(client, "associated", False):
                continue
            try:
                connected_macs.add(normalize_mac(client.mac))
            except ValueError:
                continue
        if current_mac in connected_macs:
            return None

        try:
            network_devices = self.router.get_network_devices()
        except RouterError as exc:
            LOGGER.warning(
                "No se pudo consultar el mapa de red para el cambio automático "
                "de MAC de la tablet: %s",
                exc,
            )
            return None

        candidates: list[Any] = []
        for found in network_devices:
            try:
                found_mac = normalize_mac(found.mac)
            except ValueError:
                continue
            if found_mac not in connected_macs or found_mac == current_mac:
                continue
            if not self._matches_mac_change_keyword(found.name):
                continue
            duplicate = self.db.get_device_by_mac(found_mac)
            if duplicate and duplicate["device_key"] != AUTO_MAC_DEVICE_KEY:
                LOGGER.warning(
                    "Detección automática de MAC: el equipo '%s' (%s) ya está "
                    "registrado como %s; se omite.",
                    found.name,
                    found_mac,
                    duplicate["name"],
                )
                continue
            candidates.append(found)

        if not candidates:
            return None
        if len(candidates) > 1:
            LOGGER.warning(
                "Detección automática de MAC: hay varios equipos conectados que "
                "coinciden (%s); no se cambia la MAC de la tablet.",
                ", ".join(f"{item.name} ({item.mac})" for item in candidates),
            )
            return None

        candidate = candidates[0]
        if dry_run:
            LOGGER.info(
                "Dry-run: se actualizaría la MAC de la tablet de %s a %s (%s).",
                current_mac,
                normalize_mac(candidate.mac),
                candidate.name,
            )
            return None

        actor = ActorContext(name="sistema", source="scheduler")
        try:
            result = self.update_device_mac(
                actor,
                device_key=AUTO_MAC_DEVICE_KEY,
                new_mac=candidate.mac,
                detected_name=candidate.name,
                detected_ip=candidate.ip,
                reason=f"Detección automática por nombre '{candidate.name}'",
                trigger="auto",
                now=moment,
            )
        except Exception:
            LOGGER.exception(
                "No se pudo actualizar automáticamente la MAC de la tablet a %s.",
                candidate.mac,
            )
            return None

        if result.get("sync_error"):
            LOGGER.warning(
                "MAC de la tablet actualizada automáticamente, pero el router "
                "no se sincronizó: %s",
                result["sync_error"],
            )
        else:
            LOGGER.info(
                "MAC de la tablet actualizada automáticamente de %s a %s (%s).",
                current_mac,
                result["new_mac"],
                candidate.name,
            )
        return result

    def _default_device_key(self, preferred: str = "tablet") -> str:
        if preferred in self.config.devices:
            return preferred
        return next(iter(self.config.devices))

    def find_mac_candidates(
        self, device_key: str | None = None, now: datetime | None = None
    ) -> dict[str, Any]:
        device_key = device_key or self._default_device_key()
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

        tokens = [
            token
            for token in re.split(r"[^a-z0-9]+", device.name.lower())
            if len(token) >= 3
        ]
        registered = {
            item.mac_normalized: item.name
            for item in self.config.devices.values()
            if item.key != device_key
        }
        network_devices = self.router.get_network_devices()
        for found in network_devices:
            lower_name = found.name.lower()
            matches = self._matches_mac_change_keyword(found.name) or any(
                token in lower_name for token in tokens
            )
            item = {
                "name": found.name,
                "ip": found.ip,
                "mac": found.mac,
                "matches": matches,
                "is_current": found.mac == device.mac_normalized,
                "registered_as": registered.get(found.mac),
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
        trigger: str = "manual",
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
        duplicate = self.db.get_device_by_mac(normalized)
        if duplicate and duplicate["device_key"] != device_key:
            raise ValueError(
                f"Esa MAC ya está registrada como {duplicate['name']} "
                f"({duplicate['device_key']})."
            )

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
        self.db.update_device(
            device_key,
            name=current.name,
            mac=normalized,
            updated_at=moment,
        )
        updated_devices = dict(self.config.devices)
        updated_devices[device_key] = DeviceConfig(
            key=current.key, name=current.name, mac=normalized
        )
        self._replace_devices(updated_devices)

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
            trigger=trigger,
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
        self, device_key: str | None = None, now: datetime | None = None
    ) -> dict[str, Any]:
        moment = ensure_utc(now or self.now_utc())
        device_key = device_key or self._default_device_key()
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
        config_mac = self._config_device_macs.get(device_key)
        if config_mac is None:
            try:
                config_mac = normalize_mac(changes[0]["old_mac"]) if changes else None
            except (KeyError, ValueError):
                config_mac = None
            config_mac = config_mac or device.mac_normalized
        return {
            "device_key": device_key,
            "device_name": device.name,
            "current_mac": device.mac_normalized,
            "config_mac": config_mac,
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
    def _normalize_parental_device_keys(device_keys: Iterable[str]) -> list[str]:
        if isinstance(device_keys, str):
            candidates: Iterable[str] = [device_keys]
        else:
            candidates = device_keys
        keys: list[str] = []
        for raw_key in candidates:
            key = str(raw_key or "").strip()
            if key and key not in keys:
                keys.append(key)
        return keys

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
            "group_key": rule.get("group_key") or f"legacy-{rule['id']}",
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

    def _parental_group_payload(
        self, group_key: str, rules: list[dict[str, Any]]
    ) -> dict[str, Any]:
        enabled_rules = [rule for rule in rules if rule["enabled"]]
        skipped_rules = [rule for rule in enabled_rules if rule["skipped_today"]]
        if not enabled_rules:
            status = "disabled"
        elif len(skipped_rules) == len(enabled_rules):
            status = "skipped"
        elif any(rule["active_now"] for rule in enabled_rules):
            status = "active"
        else:
            status = "scheduled"
        ordered_rules = sorted(
            rules, key=lambda rule: (rule["device_name"].casefold(), int(rule["id"]))
        )
        next_starts = [
            rule["next_start_local"]
            for rule in enabled_rules
            if rule["next_start_local"]
        ]
        first = ordered_rules[0]
        return {
            "group_key": group_key,
            "name": first["name"],
            "days": first["days"],
            "start_time": first["start_time"],
            "end_time": first["end_time"],
            "start_minute": first["start_minute"],
            "end_minute": first["end_minute"],
            "enabled": bool(enabled_rules),
            "status": status,
            "skipped_today": bool(enabled_rules)
            and len(skipped_rules) == len(enabled_rules),
            "any_skipped": bool(skipped_rules),
            "skipped_count": len(skipped_rules),
            "active_count": sum(1 for rule in enabled_rules if rule["active_now"]),
            "device_count": len(rules),
            "next_start_local": min(next_starts) if next_starts else None,
            "rules": ordered_rules,
        }

    def _parental_groups_payload(
        self, rules: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        grouped: dict[str, list[dict[str, Any]]] = {}
        for rule in rules:
            grouped.setdefault(rule["group_key"], []).append(rule)
        return [
            self._parental_group_payload(group_key, group_rules)
            for group_key, group_rules in grouped.items()
        ]

    def create_parental_rules(
        self,
        actor: ActorContext,
        *,
        device_keys: Iterable[str],
        name: str,
        days: Iterable[int],
        start_minute: int,
        end_minute: int,
        enabled: bool = True,
        now: datetime | None = None,
    ) -> list[dict[str, Any]]:
        moment = ensure_utc(now or self.now_utc())
        keys = self._normalize_parental_device_keys(device_keys)
        if not keys:
            raise ValueError("Selecciona al menos un dispositivo.")
        if any(key not in self.config.devices for key in keys):
            raise ValueError("Selecciona un dispositivo válido.")
        clean_name, clean_days, start, end = self._validate_parental_payload(
            device_key=keys[0],
            name=name,
            days=days,
            start_minute=start_minute,
            end_minute=end_minute,
            devices=self.config.devices,
        )
        rule_ids: list[int] = []
        group_key = uuid4().hex
        with self.db.transaction():
            for key in keys:
                rule_id = self.db.create_parental_rule(
                    device_key=key,
                    name=clean_name,
                    days=clean_days,
                    start_minute=start,
                    end_minute=end,
                    enabled=enabled,
                    group_key=group_key,
                    created_at=moment,
                )
                rule_ids.append(rule_id)
            for key, rule_id in zip(keys, rule_ids):
                self.db.add_parental_event(
                    event_type="created",
                    rule_id=rule_id,
                    device_key=key,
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
        rules = []
        for rule_id in rule_ids:
            rule = self._serialize_parental_rule(
                self.db.get_parental_rule(rule_id), moment
            )
            rule["sync_error"] = sync_error
            rules.append(rule)
        return rules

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
        return self.create_parental_rules(
            actor,
            device_keys=[device_key],
            name=name,
            days=days,
            start_minute=start_minute,
            end_minute=end_minute,
            enabled=enabled,
            now=now,
        )[0]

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
        with self.db.transaction():
            self.db.close_open_parental_sessions(
                rule_id=rule_id,
                ended_at=moment,
                end_reason="rule_updated",
            )
            if not self.db.update_parental_rule(
                rule_id,
                device_key=device_key,
                name=clean_name,
                days=clean_days,
                start_minute=start,
                end_minute=end,
                enabled=enabled,
                updated_at=moment,
            ):
                raise ValueError("No se pudo actualizar la regla parental.")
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
        with self.db.transaction():
            self.db.close_open_parental_sessions(
                rule_id=rule_id,
                ended_at=moment,
                end_reason="rule_deleted",
            )
            if not self.db.delete_parental_rule(rule_id):
                raise ValueError("No se pudo eliminar la regla parental.")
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

    def _get_parental_group_rules(self, group_key: str) -> list[dict[str, Any]]:
        rules = self.db.list_parental_rules_by_group(str(group_key or "").strip())
        if not rules:
            raise ValueError("La regla parental no existe.")
        return rules

    def update_parental_group(
        self,
        actor: ActorContext,
        group_key: str,
        *,
        name: str,
        days: Iterable[int],
        start_minute: int,
        end_minute: int,
        enabled: bool,
        device_keys: Iterable[str] | None = None,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        moment = ensure_utc(now or self.now_utc())
        clean_group_key = str(group_key or "").strip()
        rules = self._get_parental_group_rules(clean_group_key)
        existing_by_device: dict[str, list[dict[str, Any]]] = {}
        for rule in rules:
            existing_by_device.setdefault(rule["device_key"], []).append(rule)
        existing_keys = list(existing_by_device)
        if device_keys is None:
            target_keys = existing_keys
            if any(key not in self.config.devices for key in target_keys):
                raise ValueError("La regla incluye un dispositivo que ya no existe.")
        else:
            target_keys = self._normalize_parental_device_keys(device_keys)
            if not target_keys:
                raise ValueError("Selecciona al menos un dispositivo.")
            if any(key not in self.config.devices for key in target_keys):
                raise ValueError("Selecciona un dispositivo válido.")
        clean_name, clean_days, start, end = self._validate_parental_payload(
            device_key=target_keys[0],
            name=name,
            days=days,
            start_minute=start_minute,
            end_minute=end_minute,
            devices=self.config.devices,
        )
        target_set = set(target_keys)
        added_keys = [key for key in target_keys if key not in existing_by_device]
        kept_rules = [
            rule
            for key, group_rules in existing_by_device.items()
            if key in target_set
            for rule in group_rules
        ]
        removed_rules = [
            rule
            for key, group_rules in existing_by_device.items()
            if key not in target_set
            for rule in group_rules
        ]
        with self.db.transaction():
            for rule in kept_rules:
                rule_id = int(rule["id"])
                device_key = rule["device_key"]
                self.db.close_open_parental_sessions(
                    rule_id=rule_id,
                    ended_at=moment,
                    end_reason="rule_updated",
                )
                if not self.db.update_parental_rule(
                    rule_id,
                    device_key=device_key,
                    name=clean_name,
                    days=clean_days,
                    start_minute=start,
                    end_minute=end,
                    enabled=enabled,
                    updated_at=moment,
                ):
                    raise ValueError("No se pudo actualizar la regla parental.")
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
            for rule in removed_rules:
                rule_id = int(rule["id"])
                device_key = rule["device_key"]
                self.db.close_open_parental_sessions(
                    rule_id=rule_id,
                    ended_at=moment,
                    end_reason="rule_updated",
                )
                if not self.db.delete_parental_rule(rule_id):
                    raise ValueError("No se pudo actualizar la regla parental.")
                self.db.add_parental_event(
                    event_type="updated",
                    rule_id=rule_id,
                    device_key=device_key,
                    actor_name=actor.name,
                    actor_ip=actor.ip,
                    actor_mac=actor.mac,
                    user_agent=actor.user_agent,
                    source=actor.source,
                    message=f"Regla '{clean_name}' actualizada: dispositivo retirado.",
                    created_at=moment,
                )
            for device_key in added_keys:
                rule_id = self.db.create_parental_rule(
                    device_key=device_key,
                    name=clean_name,
                    days=clean_days,
                    start_minute=start,
                    end_minute=end,
                    enabled=enabled,
                    group_key=clean_group_key,
                    created_at=moment,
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
                    message=f"Regla '{clean_name}' actualizada: dispositivo agregado.",
                    created_at=moment,
                )
        self._reset_parental_reconcile()
        sync_error = self._apply_parental_safely(moment)
        updated_rules = [
            self._serialize_parental_rule(rule, moment)
            for rule in self.db.list_parental_rules_by_group(clean_group_key)
        ]
        for rule in updated_rules:
            rule["sync_error"] = sync_error
        return {
            "group_key": clean_group_key,
            "rules": updated_rules,
            "count": len(updated_rules),
            "sync_error": sync_error,
        }

    def delete_parental_group(
        self,
        actor: ActorContext,
        group_key: str,
        *,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        moment = ensure_utc(now or self.now_utc())
        clean_group_key = str(group_key or "").strip()
        rules = self._get_parental_group_rules(clean_group_key)
        deleted_ids: list[int] = []
        with self.db.transaction():
            for rule in rules:
                rule_id = int(rule["id"])
                self.db.close_open_parental_sessions(
                    rule_id=rule_id,
                    ended_at=moment,
                    end_reason="rule_deleted",
                )
                if not self.db.delete_parental_rule(rule_id):
                    raise ValueError("No se pudo eliminar la regla parental.")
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
                deleted_ids.append(rule_id)
        self._reset_parental_reconcile()
        sync_error = self._apply_parental_safely(moment)
        return {
            "ok": True,
            "group_key": clean_group_key,
            "deleted_ids": deleted_ids,
            "count": len(deleted_ids),
            "message": "Regla eliminada.",
            "sync_error": sync_error,
        }

    def set_parental_group_skip(
        self,
        actor: ActorContext,
        group_key: str,
        skip: bool,
        *,
        reason: str | None = None,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        moment = ensure_utc(now or self.now_utc())
        clean_group_key = str(group_key or "").strip()
        rules = self._get_parental_group_rules(clean_group_key)
        skip_date = self.local_now(moment).date().isoformat()
        rule_ids: list[int] = []
        with self.db.transaction():
            for rule in rules:
                rule_id = int(rule["id"])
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
                rule_ids.append(rule_id)
        self._reset_parental_reconcile()
        sync_error = self._apply_parental_safely(moment)
        updated_rules = [
            self._serialize_parental_rule(self.db.get_parental_rule(rule_id), moment)
            for rule_id in rule_ids
        ]
        for rule in updated_rules:
            rule["sync_error"] = sync_error
        return {
            "group_key": clean_group_key,
            "rules": updated_rules,
            "count": len(updated_rules),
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
        with self.db.transaction():
            if not enabled:
                self.db.close_open_parental_sessions(
                    rule_id=rule_id,
                    ended_at=moment,
                    end_reason="disabled",
                )
            if not self.db.set_parental_rule_enabled(
                rule_id, enabled, updated_at=moment
            ):
                raise ValueError("No se pudo actualizar la regla parental.")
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
        with self.db.transaction():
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
        groups = self._parental_groups_payload(rules)
        active_rules = [rule for rule in rules if rule["active_now"]]
        skipped = [rule for rule in rules if rule["skipped_today"]]
        stats = {
            "rules_count": len(rules),
            "groups_count": len(groups),
            "enabled_count": sum(1 for rule in rules if rule["enabled"]),
            "active_now_count": len(active_rules),
            "groups_active_now_count": sum(
                1 for group in groups if group["status"] == "active"
            ),
            "skipped_today_count": len(skipped),
            "groups_skipped_today_count": sum(
                1 for group in groups if group["status"] == "skipped"
            ),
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
            "groups": groups,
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

        active_blocks = [
            self.serialize_block(block, moment)
            for block in self.db.get_active_blocks()
        ]
        active = active_blocks[-1] if active_blocks else None
        suppressions = [
            {
                **suppression,
                "device_name": (
                    "Todos los dispositivos"
                    if suppression.get("device_key") is None
                    else self.config.devices[suppression["device_key"]].name
                    if suppression.get("device_key") in self.config.devices
                    else suppression["device_key"]
                ),
                "suppress_until_local": self.format_local(
                    suppression["suppress_until"]
                ),
                "created_at_local": self.format_local(suppression.get("created_at")),
            }
            for suppression in self.db.get_active_suppressions(moment)
        ]
        suppression = suppressions[0] if suppressions else None
        blocked_macs = {
            normalize_mac(block["mac"]) for block in active_blocks
        } | self._parental_desired_macs(moment)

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
                "blocked": device.mac_normalized in blocked_macs,
            }

        return {
            "now_local": self.format_local(moment),
            "last_check_at_local": self.format_local(last_check_at),
            "last_check": last_check,
            "last_error": last_error,
            "devices": devices,
            "active_block": active,
            "active_blocks": active_blocks,
            "suppression": suppression,
            "suppressions": suppressions,
            "automation": {
                "enabled": self.config.automation_enabled,
                "dry_run": self.config.automation_dry_run,
                "check_interval_minutes": self.config.check_interval_minutes,
                "block_duration_hours": self.config.block_duration_hours,
                "target_device": self.config.target_device,
                "target_name": self.config.target.name,
                "target_mac": self.config.target.mac_normalized,
                "monitored_devices": list(self.config.monitored_devices),
                "timezone": self.config.timezone_name,
            },
        }

    # ------------------------------------------------------------------
    # Estado de bloqueos y agenda del día
    # ------------------------------------------------------------------
    @staticmethod
    def _block_source_label(block: dict[str, Any]) -> str:
        trigger = block.get("trigger")
        if trigger == "auto":
            return "Bloqueo automático"
        if trigger == "manual":
            return "Bloqueo manual"
        return "Bloqueo"

    def _rule_window(
        self, rule: dict[str, Any], occurrence: date
    ) -> tuple[datetime, datetime]:
        """Inicio y fin UTC de la ocurrencia de una regla parental."""
        start_minute = int(rule["start_minute"])
        end_minute = int(rule["end_minute"])
        start_local = datetime.combine(
            occurrence,
            time(start_minute // 60, start_minute % 60),
            tzinfo=self.config.timezone,
        )
        if end_minute >= 1440 or end_minute <= start_minute:
            end_day = occurrence + timedelta(days=1)
            normalized_end = end_minute - 1440 if end_minute >= 1440 else end_minute
        else:
            end_day = occurrence
            normalized_end = end_minute
        end_local = datetime.combine(
            end_day,
            time(normalized_end // 60, normalized_end % 60),
            tzinfo=self.config.timezone,
        )
        return (
            start_local.astimezone(timezone.utc),
            end_local.astimezone(timezone.utc),
        )

    def _local_time_label(self, moment: datetime, day_end: datetime) -> str:
        if moment == day_end:
            return "24:00"
        return moment.astimezone(self.config.timezone).strftime("%H:%M")

    def get_schedule(self, now: datetime | None = None) -> dict[str, Any]:
        """Devuelve los dispositivos bloqueados y la agenda del día local.

        La agenda solo incluye cambios reales de estado: si un bloqueo termina
        pero una regla parental mantiene el equipo bloqueado, no se anuncia un
        desbloqueo que no ocurrirá.
        """
        moment = ensure_utc(now or self.now_utc())
        local_now = moment.astimezone(self.config.timezone)
        today = local_now.date()
        today_end = datetime.combine(
            today + timedelta(days=1),
            time.min,
            tzinfo=self.config.timezone,
        ).astimezone(timezone.utc)

        active_blocks = self.db.get_active_blocks()
        all_rules = self.db.list_parental_rules()
        active_rules = self._active_parental_rules(moment)

        blocks_by_mac: dict[str, list[dict[str, Any]]] = {}
        for block in active_blocks:
            blocks_by_mac.setdefault(normalize_mac(block["mac"]), []).append(block)
        rules_by_mac: dict[str, list[dict[str, Any]]] = {}
        for rule in active_rules:
            device = self.config.devices.get(rule["device_key"])
            if device is not None:
                rules_by_mac.setdefault(device.mac_normalized, []).append(rule)

        # Intervalos de bloqueo para calcular transiciones reales. Los bloqueos
        # activos empiezan "ahora" para la agenda aunque su inicio sea anterior.
        intervals_by_mac: dict[str, list[dict[str, Any]]] = {}

        def add_interval(
            mac: str,
            *,
            kind: str,
            start: datetime,
            end: datetime,
            start_label: str | None,
            end_label: str,
            detail: str = "",
            block_id: int | None = None,
            rule_id: int | None = None,
        ) -> None:
            if end <= moment:
                return
            intervals_by_mac.setdefault(mac, []).append(
                {
                    "kind": kind,
                    "start": start,
                    "end": end,
                    "start_label": start_label,
                    "end_label": end_label,
                    "detail": detail,
                    "block_id": block_id,
                    "rule_id": rule_id,
                }
            )

        for block in active_blocks:
            end = from_iso(block["planned_end_at"])
            if end <= moment:
                continue
            label = self._block_source_label(block)
            add_interval(
                normalize_mac(block["mac"]),
                kind="block",
                start=moment,
                end=end,
                start_label=None,
                end_label=f"Fin de {label.lower()}",
                block_id=int(block["id"]),
            )

        for rule in active_rules:
            device = self.config.devices.get(rule["device_key"])
            if device is None:
                continue
            occurrence = self._rule_occurrence_date(rule, moment)
            if occurrence is None:
                continue
            start, end = self._rule_window(rule, occurrence)
            window = (
                f"{self._format_minute(int(rule['start_minute']))}–"
                f"{self._format_minute(int(rule['end_minute']))}"
            )
            add_interval(
                device.mac_normalized,
                kind="parental",
                start=start,
                end=end,
                start_label="Inicio de regla parental",
                end_label="Fin de regla parental",
                detail=f"'{rule['name']}' · {window}",
                rule_id=int(rule["id"]),
            )

        # Reglas que todavía empezarán hoy; su fin puede caer hoy o pasada la
        # medianoche. Solo se agenda el fin si ocurre dentro del día local.
        for rule in all_rules:
            device = self.config.devices.get(rule["device_key"])
            if device is None:
                continue
            next_start = self._rule_next_start(rule, moment)
            if next_start is None or not (moment < next_start <= today_end):
                continue
            occurrence = next_start.astimezone(self.config.timezone).date()
            _, end = self._rule_window(rule, occurrence)
            window = (
                f"{self._format_minute(int(rule['start_minute']))}–"
                f"{self._format_minute(int(rule['end_minute']))}"
            )
            add_interval(
                device.mac_normalized,
                kind="parental",
                start=next_start,
                end=end,
                start_label="Inicio de regla parental",
                end_label="Fin de regla parental",
                detail=f"'{rule['name']}' · {window}",
                rule_id=int(rule["id"]),
            )

        blocked_devices: list[dict[str, Any]] = []
        upcoming_events: list[dict[str, Any]] = []
        for key, device in self.config.devices.items():
            device_blocks = blocks_by_mac.get(device.mac_normalized, [])
            device_rules = rules_by_mac.get(device.mac_normalized, [])
            intervals = intervals_by_mac.get(device.mac_normalized, [])
            if not device_blocks and not device_rules and not intervals:
                continue

            sources: list[dict[str, Any]] = []
            ends: list[datetime] = []
            for block in device_blocks:
                end = from_iso(block["planned_end_at"])
                ends.append(end)
                label = self._block_source_label(block)
                sources.append(
                    {
                        "kind": "block",
                        "label": label,
                        "block_id": int(block["id"]),
                        "trigger": block.get("trigger"),
                        "started_at_local": self.format_local(block.get("started_at")),
                        "ends_at_local": self.format_local(end),
                        "time_local": self._local_time_label(end, today_end),
                        "remaining_seconds": max(
                            0, int((end - moment).total_seconds())
                        ),
                        "pending": end <= moment,
                    }
                )

            for rule in device_rules:
                occurrence = self._rule_occurrence_date(rule, moment)
                if occurrence is None:
                    continue
                start, end = self._rule_window(rule, occurrence)
                ends.append(end)
                window = (
                    f"{self._format_minute(int(rule['start_minute']))}–"
                    f"{self._format_minute(int(rule['end_minute']))}"
                )
                sources.append(
                    {
                        "kind": "parental",
                        "label": f"Regla parental '{rule['name']}'",
                        "rule_id": int(rule["id"]),
                        "rule_name": rule["name"],
                        "window": window,
                        "starts_at_local": self.format_local(start),
                        "ends_at_local": self.format_local(end),
                        "time_local": self._local_time_label(end, today_end),
                        "remaining_seconds": max(
                            0, int((end - moment).total_seconds())
                        ),
                        "pending": False,
                    }
                )

            if ends:
                max_end = max(ends)
                pending_unblock = max_end <= moment
                blocked_devices.append(
                    {
                        "device_key": key,
                        "device_name": device.name,
                        "mac": device.mac_normalized,
                        "sources": sources,
                        "block_ids": [
                            int(block["id"]) for block in device_blocks
                        ],
                        "parental_rule_ids": [
                            int(rule["id"]) for rule in device_rules
                        ],
                        "parental_rule_names": [
                            rule["name"] for rule in device_rules
                        ],
                        "has_manual_block": bool(device_blocks),
                        "next_unblock_local": (
                            self.format_local(max_end)
                            if not pending_unblock
                            else None
                        ),
                        "next_unblock_time_local": (
                            self._local_time_label(max_end, today_end)
                            if not pending_unblock
                            else None
                        ),
                        "next_unblock_today": bool(
                            not pending_unblock and max_end <= today_end
                        ),
                        "next_unblock_seconds": (
                            max(0, int((max_end - moment).total_seconds()))
                            if not pending_unblock
                            else 0
                        ),
                        "pending_unblock": pending_unblock,
                    }
                )

            if not intervals:
                continue
            state = any(
                interval["start"] <= moment < interval["end"]
                for interval in intervals
            )
            transition_times = sorted(
                {
                    at
                    for interval in intervals
                    for at in (interval["start"], interval["end"])
                    if moment < at <= today_end
                }
            )
            for at in transition_times:
                after = any(
                    interval["start"] <= at < interval["end"]
                    for interval in intervals
                )
                if after == state:
                    continue
                causes = [
                    interval
                    for interval in intervals
                    if (
                        interval["start"] == at
                        if after
                        else interval["end"] == at
                    )
                ]
                labels: list[str] = []
                details: list[str] = []
                for cause in causes:
                    label = (
                        cause["start_label"] if after else cause["end_label"]
                    )
                    if label and label not in labels:
                        labels.append(label)
                    detail = cause.get("detail") or ""
                    if detail and detail not in details:
                        details.append(detail)
                upcoming_events.append(
                    {
                        "kind": "block" if after else "unblock",
                        "at": to_iso(at),
                        "at_local": self.format_local(at),
                        "time_local": self._local_time_label(at, today_end),
                        "seconds_until": max(
                            0, int((at - moment).total_seconds())
                        ),
                        "device_key": key,
                        "device_name": device.name,
                        "mac": device.mac_normalized,
                        "source_label": (
                            " · ".join(labels)
                            or ("Inicio de bloqueo" if after else "Desbloqueo")
                        ),
                        "detail": " · ".join(details),
                    }
                )
                state = after

        blocked_devices.sort(
            key=lambda item: (
                0 if item["pending_unblock"] else 1,
                item["next_unblock_seconds"],
                item["device_name"].lower(),
            )
        )
        upcoming_events.sort(
            key=lambda value: (
                from_iso(value["at"]),
                0 if value["kind"] == "block" else 1,
                value["device_name"].lower(),
            )
        )

        return {
            "now": to_iso(moment),
            "now_local": self.format_local(moment),
            "timezone": self.config.timezone_name,
            "blocked_count": len(blocked_devices),
            "blocked_devices": blocked_devices,
            "upcoming_count": len(upcoming_events),
            "upcoming": upcoming_events,
            "next_event": upcoming_events[0] if upcoming_events else None,
            "today_blocks": sum(
                1 for item in upcoming_events if item["kind"] == "block"
            ),
            "today_unblocks": sum(
                1 for item in upcoming_events if item["kind"] == "unblock"
            ),
            "automation": {
                "enabled": self.config.automation_enabled,
                "dry_run": self.config.automation_dry_run,
            },
        }

    def get_public_schedule(self, now: datetime | None = None) -> dict[str, Any]:
        """Versión sin MAC ni identificadores internos para la pantalla del PIN."""
        schedule = self.get_schedule(now)
        blocked_devices = [
            {
                "device_name": item["device_name"],
                "sources": [
                    {
                        "kind": source["kind"],
                        "label": source["label"],
                        "window": source.get("window"),
                        "ends_at_local": source.get("ends_at_local"),
                    }
                    for source in item["sources"]
                ],
                "next_unblock_local": item["next_unblock_local"],
                "next_unblock_time_local": item["next_unblock_time_local"],
                "next_unblock_today": item["next_unblock_today"],
                "next_unblock_seconds": item["next_unblock_seconds"],
                "pending_unblock": item["pending_unblock"],
            }
            for item in schedule["blocked_devices"]
        ]
        upcoming = [
            {
                "kind": item["kind"],
                "at_local": item["at_local"],
                "time_local": item["time_local"],
                "seconds_until": item["seconds_until"],
                "device_name": item["device_name"],
                "source_label": item["source_label"],
                "detail": item["detail"],
            }
            for item in schedule["upcoming"]
        ]
        return {
            "now_local": schedule["now_local"],
            "timezone": schedule["timezone"],
            "blocked_count": schedule["blocked_count"],
            "blocked_devices": blocked_devices,
            "upcoming_count": schedule["upcoming_count"],
            "upcoming": upcoming,
            "next_event": upcoming[0] if upcoming else None,
            "today_blocks": schedule["today_blocks"],
            "today_unblocks": schedule["today_unblocks"],
            "automation_enabled": schedule["automation"]["enabled"],
        }
