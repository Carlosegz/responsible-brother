#!/usr/bin/env python
"""Diagnóstico de la tabla de Control Parental (reglas manuales por horario).

No es el mecanismo que usa la automatización: esta usa MAC Authentication.
No uses la MAC del proyector si no quieres bloquearlo. Por defecto crea una regla
en un horario inactivo (lunes 03:00-03:01) para validar la API sin cortar tráfico.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.bootstrap import build_context  # noqa: E402
from app.router import RouterError  # noqa: E402
from app.utils import normalize_mac  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="Smoke test de reglas parentales.")
    parser.add_argument("--mac", required=True, help="MAC de prueba (no la del proyector).")
    parser.add_argument("--rule-name", default="AUTO_SMOKE", help="Nombre de la regla temporal.")
    parser.add_argument("--start", default="03:00", help="Hora inicio HH:MM.")
    parser.add_argument("--stop", default="03:01", help="Hora fin HH:MM.")
    parser.add_argument(
        "--days",
        nargs="+",
        default=["Mon"],
        choices=["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"],
        help="Días de la regla temporal.",
    )
    parser.add_argument("--config", type=str, default=None, help="Ruta a config.yaml.")
    args = parser.parse_args()

    mac = normalize_mac(args.mac)
    context = build_context(config_path=args.config)
    created = False
    try:
        context.router.login()
        existing = context.router.list_parental_rules()
        context.router.remove_parental_rule(args.rule_name, mac)
        rule = context.router.add_parental_block(
            mac,
            args.rule_name,
            days=args.days,
            start=args.start,
            stop=args.stop,
        )
        created = True
        after_add = context.router.list_parental_rules()
        payload = {
            "ok": True,
            "created_rule": {
                "index": rule.index,
                "name": rule.name,
                "mac": rule.mac,
                "days": list(rule.days),
                "start": rule.start,
                "stop": rule.stop,
            },
            "rules_before": len(existing),
            "rules_after_add": len(after_add),
        }
    except (RouterError, ValueError) as exc:
        payload = {"ok": False, "error": str(exc)}
    finally:
        try:
            if created or context.router.list_parental_rules():
                context.router.remove_parental_rule(args.rule_name, mac)
        except Exception as exc:  # noqa: BLE001
            payload = {"ok": False, "error": f"Falló la limpieza: {exc}"}
        finally:
            context.router.close()
            context.db.close()

    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0 if payload.get("ok") else 2


if __name__ == "__main__":
    raise SystemExit(main())
