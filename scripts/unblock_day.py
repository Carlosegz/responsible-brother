#!/usr/bin/env python
"""Levanta bloqueos por dispositivo y aplica una supresión temporal."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.actors import build_actor  # noqa: E402
from app.bootstrap import build_context  # noqa: E402
from app.router import RouterError  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Levanta los bloqueos seleccionados y evita nuevos bloqueos por el "
            "tiempo indicado. Sin --device levanta todos los activos; sin "
            "duración usa el resto del día."
        )
    )
    parser.add_argument(
        "--actor",
        required=True,
        help="Nombre de la persona que levanta el bloqueo (obligatorio para auditoría).",
    )
    parser.add_argument("--reason", default=None, help="Motivo opcional del desbloqueo.")
    parser.add_argument("--actor-ip", default=None, help="IP del actor (opcional).")
    parser.add_argument("--actor-mac", default=None, help="MAC del actor (opcional).")
    duration = parser.add_mutually_exclusive_group()
    duration.add_argument(
        "--minutes",
        type=int,
        default=None,
        help="Desbloquear solo durante N minutos (1-1440).",
    )
    duration.add_argument(
        "--rest-of-day",
        action="store_true",
        help="Desbloquear hasta la medianoche local (comportamiento por defecto).",
    )
    parser.add_argument(
        "--device",
        action="append",
        default=None,
        help=(
            "Clave del dispositivo a desbloquear; puede repetirse. "
            "Sin esta opción se levantan todos los bloqueos activos."
        ),
    )
    parser.add_argument("--config", type=str, default=None, help="Ruta a config.yaml.")
    args = parser.parse_args()

    context = build_context(config_path=args.config)
    router_host = (
        urlparse(context.service.config.router_base_url).hostname or "192.168.1.1"
    )
    try:
        actor = build_actor(
            args.actor,
            source="script",
            ip=args.actor_ip,
            mac=args.actor_mac,
            router_host=router_host,
        )
        result = context.service.unblock_for_day(
            actor,
            reason=args.reason,
            duration_minutes=args.minutes,
            until_end_of_day=args.rest_of_day,
            device_keys=args.device,
        )
    except ValueError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False, indent=2))
        return 1
    except RouterError as exc:
        print(
            json.dumps(
                {"ok": False, "error": f"Error del router: {exc}"},
                ensure_ascii=False,
                indent=2,
            )
        )
        return 2
    except Exception as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False, indent=2))
        return 2
    finally:
        context.router.close()
        context.db.close()

    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
