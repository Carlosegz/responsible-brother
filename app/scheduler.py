"""Planificador periódico de verificaciones y expiraciones."""

from __future__ import annotations

import logging
import threading
from datetime import timedelta
from typing import Optional

from .service import AutomationService

LOGGER = logging.getLogger(__name__)


class Scheduler:
    """Ejecuta expiraciones cada tick y el chequeo según la configuración viva."""

    def __init__(
        self,
        service: AutomationService,
        *,
        tick_seconds: float = 30.0,
        run_immediately: bool = True,
    ):
        self.service = service
        self.tick_seconds = max(5.0, float(tick_seconds))
        self.run_immediately = run_immediately

    def run_forever(self, stop_event: Optional[threading.Event] = None) -> None:
        stop = stop_event or threading.Event()
        now = self.service.now_utc()
        next_check = now if self.run_immediately else now + timedelta(
            seconds=self.service.config.check_interval_seconds
        )
        LOGGER.info(
            "Scheduler iniciado. Chequeo cada %s min, expiraciones cada %ss.",
            self.service.config.check_interval_minutes,
            int(self.tick_seconds),
        )

        while not stop.is_set():
            current = self.service.now_utc()

            # Las expiraciones se revisan con frecuencia para respetar la hora de fin.
            try:
                self.service.process_expirations(current)
            except Exception:
                LOGGER.exception("Error procesando expiraciones de bloqueo.")

            try:
                self.service.process_parental(current)
            except Exception:
                LOGGER.exception("Error procesando reglas parentales.")

            try:
                if self.service.consume_immediate_check():
                    next_check = current
            except Exception:
                LOGGER.exception("Error leyendo la solicitud de chequeo inmediato.")

            if current >= next_check:
                try:
                    result = self.service.check_cycle(current)
                    LOGGER.info(
                        "Chequeo: %s | ambos=%s | %s",
                        result.get("action"),
                        result.get("both_connected"),
                        result.get("message"),
                    )
                except Exception:
                    LOGGER.exception("Error inesperado en el ciclo de verificación.")
                next_check = current + timedelta(
                    seconds=self.service.config.check_interval_seconds
                )

            stop.wait(self.tick_seconds)

    def start_background(self) -> threading.Thread:
        thread = threading.Thread(
            target=self.run_forever,
            name="mac-restriction-scheduler",
            daemon=True,
        )
        thread.start()
        return thread
