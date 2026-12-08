#!/usr/bin/env python
"""Bloquea manualmente uno o varios dispositivos por MAC."""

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
            "Crea un bloqueo manual por MAC. Por defecto usa el dispositivo "
            "objetivo y exige que objetivo y monitoreados estén conectados."
        )
    )
    parser.add_argument("--actor", required=True, help="Nombre de quien bloquea.")
    parser.add_argument("--reason", default=None, help="Motivo opcional.")
    duration = parser.add_mutually_exclusive_group()
    duration.add_argument(
        "--minutes",
        type=int,
        default=None,
        help="Duración en minutos (1-1440). Si se omite, usa 2 horas.",
    )
    duration.add_argument(
        "--rest-of-day",
        action="store_true",
        help="Bloquear hasta la medianoche local.",
    )
    parser.add_argument(
        "--device",
        action="append",
        default=None,
        help=(
            "Clave del dispositivo a bloquear; puede repetirse. "
            "Por defecto usa el dispositivo objetivo."
        ),
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Permite bloquear aunque ambos dispositivos no estén conectados.",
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
            router_host=router_host,
        )
        result = context.service.manual_block(
            actor,
            reason=args.reason,
            duration_minutes=args.minutes,
            until_end_of_day=args.rest_of_day,
            device_keys=args.device,
            require_both_connected=not args.force,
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
