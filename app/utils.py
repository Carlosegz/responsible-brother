"""Utilidades comunes del proyecto."""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any

MAC_RE = re.compile(r"^[0-9A-F]{2}(?::[0-9A-F]{2}){5}$")


def normalize_mac(mac: str) -> str:
    """Normaliza una MAC a mayúsculas separadas por dos puntos."""
    if not mac:
        raise ValueError("La dirección MAC está vacía.")
    cleaned = re.sub(r"[^0-9A-Fa-f]", "", mac).upper()
    if len(cleaned) != 12:
        raise ValueError(f"Dirección MAC inválida: {mac!r}")
    formatted = ":".join(cleaned[i : i + 2] for i in range(0, 12, 2))
    if not MAC_RE.match(formatted):
        raise ValueError(f"Dirección MAC inválida: {mac!r}")
    return formatted


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def ensure_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def to_iso(value: datetime) -> str:
    """Convierte un datetime a ISO-8601 UTC con offset explícito."""
    return ensure_utc(value).isoformat(timespec="seconds")


def from_iso(value: str) -> datetime:
    return ensure_utc(datetime.fromisoformat(value))


def strip_html_tags(value: str) -> str:
    text = re.sub(r"<[^>]+>", " ", value)
    text = text.replace("&nbsp;", " ")
    return re.sub(r"\s+", " ", text).strip()


def json_safe(value: Any) -> Any:
    """Convierte valores datetime a ISO para respuestas JSON."""
    if isinstance(value, datetime):
        return value.isoformat(timespec="seconds")
    if isinstance(value, dict):
        return {k: json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [json_safe(v) for v in value]
    return value
