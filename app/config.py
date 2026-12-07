"""Carga y validación de la configuración."""

from __future__ import annotations

import os
import secrets
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import yaml
from dotenv import load_dotenv

from .utils import normalize_mac

BASE_DIR = Path(__file__).resolve().parent.parent


class ConfigError(RuntimeError):
    """Error de configuración con un mensaje entendible."""


@dataclass(frozen=True)
class DeviceConfig:
    key: str
    name: str
    mac: str

    @property
    def mac_normalized(self) -> str:
        return normalize_mac(self.mac)


@dataclass(frozen=True)
class AppConfig:
    base_dir: Path
    router_base_url: str
    router_verify_tls: bool
    router_timeout_seconds: float
    router_password: str
    mac_auth_ssid_index: int
    devices: dict[str, DeviceConfig]
    automation_enabled: bool
    automation_dry_run: bool
    target_device: str
    monitored_devices: tuple[str, ...]
    check_interval_minutes: int
    block_duration_hours: float
    timezone_name: str
    timezone: ZoneInfo
    web_host: str
    web_port: int
    db_path: Path
    log_path: Path
    log_level: str
    dashboard_pin: str
    secret_key: str

    @property
    def target(self) -> DeviceConfig:
        return self.devices[self.target_device]

    @property
    def monitored(self) -> list[DeviceConfig]:
        return [self.devices[key] for key in self.monitored_devices]

    @property
    def block_duration_seconds(self) -> float:
        return self.block_duration_hours * 3600.0

    @property
    def check_interval_seconds(self) -> float:
        return self.check_interval_minutes * 60.0


def _as_bool(value: Any, name: str) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in {"true", "1", "yes", "si", "sí"}:
            return True
        if lowered in {"false", "0", "no"}:
            return False
    raise ConfigError(f"El valor de {name} debe ser booleano.")


def _as_int(value: Any, name: str, minimum: int | None = None) -> int:
    try:
        result = int(value)
    except (TypeError, ValueError) as exc:
        raise ConfigError(f"El valor de {name} debe ser un entero.") from exc
    if minimum is not None and result < minimum:
        raise ConfigError(f"El valor de {name} debe ser >= {minimum}.")
    return result


def _as_float(value: Any, name: str, minimum: float | None = None) -> float:
    try:
        result = float(value)
    except (TypeError, ValueError) as exc:
        raise ConfigError(f"El valor de {name} debe ser numérico.") from exc
    if minimum is not None and result < minimum:
        raise ConfigError(f"El valor de {name} debe ser >= {minimum}.")
    return result


def _resolve_path(base_dir: Path, value: str) -> Path:
    path = Path(value)
    if not path.is_absolute():
        path = base_dir / path
    return path.resolve()


def load_app_config(
    config_path: str | Path | None = None,
    env_path: str | Path | None = None,
) -> AppConfig:
    """Carga config.yaml y .env, valida todo y devuelve un objeto inmutable."""
    base_dir = BASE_DIR
    config_file = Path(config_path) if config_path else base_dir / "config.yaml"
    env_file = Path(env_path) if env_path else base_dir / ".env"

    if not config_file.exists():
        raise ConfigError(f"No se encontró el archivo de configuración: {config_file}")

    load_dotenv(env_file, override=False)

    try:
        raw = yaml.safe_load(config_file.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as exc:
        raise ConfigError(f"config.yaml no es YAML válido: {exc}") from exc

    if not isinstance(raw, dict):
        raise ConfigError("config.yaml debe contener un objeto en la raíz.")

    router_raw = raw.get("router") or {}
    mac_auth_raw = raw.get("mac_auth") or {}
    devices_raw = raw.get("devices") or {}
    automation_raw = raw.get("automation") or {}
    web_raw = raw.get("web") or {}
    db_raw = raw.get("database") or {}
    logging_raw = raw.get("logging") or {}

    if not isinstance(devices_raw, dict) or not devices_raw:
        raise ConfigError("config.yaml debe definir al menos un dispositivo en 'devices'.")

    devices: dict[str, DeviceConfig] = {}
    for key, data in devices_raw.items():
        if not isinstance(data, dict):
            raise ConfigError(f"El dispositivo {key!r} debe ser un objeto.")
        name = str(data.get("name") or key).strip()
        mac_raw = data.get("mac")
        if not mac_raw:
            raise ConfigError(f"El dispositivo {key!r} no tiene 'mac'.")
        try:
            mac = normalize_mac(str(mac_raw))
        except ValueError as exc:
            raise ConfigError(f"MAC inválida para {key!r}: {mac_raw!r}") from exc
        devices[str(key)] = DeviceConfig(key=str(key), name=name, mac=mac)

    target_device = str(automation_raw.get("target_device") or "").strip()
    if target_device not in devices:
        raise ConfigError(
            "automation.target_device debe ser una clave de 'devices'. "
            f"Valor actual: {target_device!r}"
        )

    monitored_raw = automation_raw.get("monitored_devices") or []
    if not isinstance(monitored_raw, list) or not monitored_raw:
        raise ConfigError("automation.monitored_devices debe ser una lista no vacía.")
    monitored_devices = tuple(str(item) for item in monitored_raw)
    missing = [item for item in monitored_devices if item not in devices]
    if missing:
        raise ConfigError(f"Dispositivos monitoreados desconocidos: {missing}")
    if target_device not in monitored_devices:
        raise ConfigError("El dispositivo objetivo debe estar dentro de monitored_devices.")

    tz_name = str(automation_raw.get("timezone") or "America/Bogota")
    try:
        tz = ZoneInfo(tz_name)
    except ZoneInfoNotFoundError as exc:
        raise ConfigError(
            f"Zona horaria inválida: {tz_name!r}. Instala 'tzdata' si estás en Windows."
        ) from exc

    base_url = str(router_raw.get("base_url") or "https://192.168.1.1:8000").rstrip("/")
    if not base_url.startswith(("https://", "http://")):
        raise ConfigError("router.base_url debe iniciar con https:// o http://.")

    router_password = os.getenv("ROUTER_PASSWORD", "").strip()
    if not router_password:
        raise ConfigError(
            "Falta ROUTER_PASSWORD en .env. Copia .env.example a .env y complétalo."
        )

    pin = os.getenv("DASHBOARD_PIN", "").strip()
    secret_key = os.getenv("FLASK_SECRET_KEY", "").strip()
    if not secret_key:
        secret_key = secrets.token_hex(32)

    automation_enabled = _as_bool(automation_raw.get("enabled", True), "automation.enabled")
    automation_dry_run = _as_bool(
        automation_raw.get("dry_run", False), "automation.dry_run"
    )

    db_path = _resolve_path(base_dir, str(db_raw.get("path") or "data/audit.db"))
    log_path = _resolve_path(base_dir, str(logging_raw.get("path") or "logs/app.log"))

    mac_auth_ssid_index = _as_int(
        mac_auth_raw.get("ssid_index", 0), "mac_auth.ssid_index", 0
    )
    if mac_auth_ssid_index > 3:
        raise ConfigError("mac_auth.ssid_index debe estar entre 0 y 3.")

    return AppConfig(
        base_dir=base_dir,
        router_base_url=base_url,
        router_verify_tls=_as_bool(
            router_raw.get("verify_tls", False), "router.verify_tls"
        ),
        router_timeout_seconds=_as_float(
            router_raw.get("timeout_seconds", 25), "router.timeout_seconds", 5
        ),
        router_password=router_password,
        mac_auth_ssid_index=mac_auth_ssid_index,
        devices=devices,
        automation_enabled=automation_enabled,
        automation_dry_run=automation_dry_run,
        target_device=target_device,
        monitored_devices=monitored_devices,
        check_interval_minutes=_as_int(
            automation_raw.get("check_interval_minutes", 30),
            "automation.check_interval_minutes",
            1,
        ),
        block_duration_hours=_as_float(
            automation_raw.get("block_duration_hours", 2),
            "automation.block_duration_hours",
            0.1,
        ),
        timezone_name=tz_name,
        timezone=tz,
        web_host=str(web_raw.get("host") or "0.0.0.0"),
        web_port=_as_int(web_raw.get("port", 8080), "web.port", 1),
        db_path=db_path,
        log_path=log_path,
        log_level=str(logging_raw.get("level") or "INFO").upper(),
        dashboard_pin=pin,
        secret_key=secret_key,
    )
