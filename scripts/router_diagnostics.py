#!/usr/bin/env python
"""Diagnóstico de solo lectura: sesión, clientes conectados y reglas parentales."""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.bootstrap import build_context  # noqa: E402
from app.router import RouterError  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="Diagnóstico del router.")
    parser.add_argument("--config", type=str, default=None, help="Ruta a config.yaml.")
    args = parser.parse_args()

    context = build_context(config_path=args.config)
    try:
        context.router.login()
        clients = context.router.get_clients()
        rules = context.router.list_parental_rules()
        mac_auth = {
            band: context.router.get_mac_auth_snapshot(
                context.config.mac_auth_ssid_index, band=band
            )
            for band in ("2.4G", "5G")
        }
        payload = {
            "ok": True,
            "clients": [asdict(client) for client in clients],
            "mac_auth": mac_auth,
            "parental_rules": [
                {
                    "index": rule.index,
                    "name": rule.name,
                    "mac": rule.mac,
                    "days": list(rule.days),
                    "start": rule.start,
                    "stop": rule.stop,
                }
                for rule in rules
            ],
            "parental_rule_count": len(rules),
        }
    except RouterError as exc:
        payload = {"ok": False, "error": str(exc)}
    finally:
        context.router.close()
        context.db.close()

    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0 if payload.get("ok") else 2


if __name__ == "__main__":
    raise SystemExit(main())
