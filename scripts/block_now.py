#!/usr/bin/env python
"""Bloquea manualmente el proyector durante la duración configurada."""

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
        description="Crea un bloqueo manual del dispositivo objetivo."
    )
    parser.add_argument("--actor", required=True, help="Nombre de quien bloquea.")
    parser.add_argument("--reason", default=None, help="Motivo opcional.")
    parser.add_argument("--config", type=str, default=None, help="Ruta a config.yaml.")
    args = parser.parse_args()

    context = build_context(config_path=args.config)
    router_host = urlparse(context.config.router_base_url).hostname or "192.168.1.1"
    try:
        actor = build_actor(
            args.actor,
            source="script",
            router_host=router_host,
        )
        result = context.service.manual_block(actor, reason=args.reason)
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
