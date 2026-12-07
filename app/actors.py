"""Identificación del actor que ejecuta un desbloqueo manual."""

from __future__ import annotations

import platform
import re
import socket
import subprocess
import uuid
from dataclasses import dataclass
from typing import Optional


@dataclass(frozen=True)
class ActorContext:
    name: str
    ip: Optional[str] = None
    mac: Optional[str] = None
    user_agent: Optional[str] = None
    source: str = "script"

    def as_details(self) -> str:
        parts = [f"actor={self.name}"]
        if self.ip:
            parts.append(f"ip={self.ip}")
        if self.mac:
            parts.append(f"mac={self.mac}")
        if self.source:
            parts.append(f"source={self.source}")
        return "; ".join(parts)


def _format_mac(value: int) -> str:
    raw = f"{value:012X}"[-12:]
    return ":".join(raw[i : i + 2] for i in range(0, 12, 2))


def local_mac_address() -> Optional[str]:
    """Mejor esfuerzo para obtener la MAC del equipo donde corre el script."""
    try:
        node = uuid.getnode()
        if node and (node >> 40) % 2 == 0:  # bit de multicast/local no fijado
            return _format_mac(node)
    except Exception:
        pass
    return None


def local_ip_towards(host: str | None = None) -> Optional[str]:
    """Obtiene la IP local usada para salir hacia el router."""
    target = host or "192.168.1.1"
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.settimeout(1.0)
            sock.connect((target, 80))
            return sock.getsockname()[0]
    except Exception:
        try:
            return socket.gethostbyname(socket.gethostname())
        except Exception:
            return None


def resolve_mac_from_ip(ip: str | None) -> Optional[str]:
    """Intenta resolver la MAC de una IP usando la tabla ARP/neigh del sistema."""
    if not ip:
        return None
    if ip in {"127.0.0.1", "::1", "localhost"}:
        return local_mac_address()

    commands: list[list[str]] = []
    system = platform.system().lower()
    if system == "windows":
        commands.append(["arp", "-a", ip])
    else:
        commands.append(["ip", "neigh", "show", ip])
        commands.append(["arp", "-n", ip])

    mac_pattern = re.compile(
        r"([0-9A-Fa-f]{2}(?:[-:][0-9A-Fa-f]{2}){5})", re.IGNORECASE
    )
    for command in commands:
        try:
            result = subprocess.run(
                command,
                capture_output=True,
                text=True,
                timeout=3,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            continue
        match = mac_pattern.search(result.stdout)
        if match:
            return match.group(1).replace("-", ":").upper()
    return None


def build_actor(
    name: str,
    source: str,
    ip: str | None = None,
    mac: str | None = None,
    user_agent: str | None = None,
    router_host: str | None = None,
) -> ActorContext:
    clean_name = (name or "").strip()
    if not clean_name:
        raise ValueError("El nombre de quien realiza la acción es obligatorio.")
    if len(clean_name) > 80:
        raise ValueError("El nombre no puede superar los 80 caracteres.")

    resolved_ip = ip or local_ip_towards(router_host)
    resolved_mac = mac or resolve_mac_from_ip(resolved_ip)
    return ActorContext(
        name=clean_name,
        ip=resolved_ip,
        mac=resolved_mac,
        user_agent=user_agent,
        source=source,
    )
