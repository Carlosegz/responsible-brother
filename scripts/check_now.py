#!/usr/bin/env python
"""Ejecuta un ciclo de verificación (útil para Task Scheduler o cron)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.bootstrap import build_context  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Verifica dispositivos y aplica/levanta el bloqueo si corresponde."
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Solo informa lo que haría, sin modificar router ni auditoría.",
    )
    parser.add_argument("--config", type=str, default=None, help="Ruta a config.yaml.")
    args = parser.parse_args()

    context = build_context(config_path=args.config)
    try:
        result = context.service.check_cycle(dry_run=args.dry_run)
    except Exception as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False, indent=2))
        return 2
    finally:
        context.router.close()
        context.db.close()

    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 2 if result.get("action") == "error" else 0


if __name__ == "__main__":
    raise SystemExit(main())
