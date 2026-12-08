"""Punto de entrada: dashboard web + scheduler en segundo plano."""

from __future__ import annotations

import logging
import sys

from waitress import serve

from app.bootstrap import build_context
from app.scheduler import Scheduler
from app.web import create_app

LOGGER = logging.getLogger(__name__)


def main() -> int:
    try:
        context = build_context()
    except Exception as exc:
        print(f"Error de configuración: {exc}", file=sys.stderr)
        return 1

    config = context.config
    app = create_app(context.service, config)

    # El scheduler se inicia siempre: aunque la automatización esté apagada,
    # debe procesar expiraciones y reglas parentales, y debe poder activarse en
    # caliente desde la pestaña Configuración.
    scheduler = Scheduler(context.service)
    scheduler.start_background()
    if not config.automation_enabled:
        LOGGER.warning(
            "La automatización está deshabilitada en la configuración inicial; "
            "puede activarse desde la web."
        )

    LOGGER.info(
        "Dashboard disponible en http://%s:%s (PIN: %s)",
        config.web_host,
        config.web_port,
        "configurado" if config.dashboard_pin else "SIN PROTECCIÓN",
    )
    try:
        serve(app, host=config.web_host, port=config.web_port, threads=8)
    except KeyboardInterrupt:
        LOGGER.info("Servidor detenido por el usuario.")
    finally:
        context.router.close()
        context.db.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
