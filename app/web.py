"""Dashboard web y API para auditoría y desbloqueo manual."""

from __future__ import annotations

import hmac
import logging
import threading
import time
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any
from urllib.parse import urlparse
from uuid import uuid4

from flask import (
    Flask,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    url_for,
)

from .actors import build_actor
from .config import AppConfig
from .router import RouterError
from .service import AutomationService

LOGGER = logging.getLogger(__name__)

REASON_LABELS = {
    "auto_expiry": "Expiración programada",
    "auto_monitored_disconnect": "Desconexión de dispositivo monitoreado",
    "manual": "Manual",
    "db_error": "Error de base de datos",
    "rule_missing": "Regla faltante",
    "sin_motivo": "Sin motivo",
}


def _safe_next(value: str | None) -> str:
    if not value:
        return "/"
    if not value.startswith("/") or value.startswith("//"):
        return "/"
    return value


def _actor_from_request(actor_name: str, config: AppConfig):
    forwarded = request.headers.get("X-Forwarded-For", "")
    remote_ip = (
        forwarded.split(",")[0].strip()
        if forwarded
        else (request.remote_addr or "")
    )
    router_host = urlparse(config.router_base_url).hostname or "192.168.1.1"
    return build_actor(
        actor_name,
        source="dashboard",
        ip=remote_ip or None,
        user_agent=request.user_agent.string,
        router_host=router_host,
    )


def _as_bool(value: Any, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"1", "true", "yes", "si", "sí", "on"}


def _require_actor(payload: dict[str, Any], config: AppConfig):
    name = str(payload.get("actor") or "").strip()
    if not name:
        raise ValueError("Debes indicar tu nombre para registrar la acción.")
    return _actor_from_request(name, config)


def _parse_device_keys(payload: dict[str, Any]) -> list[str] | None:
    raw = payload.get("device_keys")
    if raw is None:
        single = payload.get("device_key")
        if single in (None, ""):
            return None
        return [str(single).strip()]
    if isinstance(raw, str):
        return [raw.strip()] if raw.strip() else None
    if not isinstance(raw, (list, tuple)):
        raise ValueError("device_keys debe ser una lista de dispositivos.")
    keys = [str(item).strip() for item in raw if str(item).strip()]
    if not keys:
        raise ValueError("Selecciona al menos un dispositivo.")
    return keys


def _parse_duration(
    payload: dict[str, Any], *, default_rest_of_day: bool
) -> tuple[int | None, bool]:
    mode = str(payload.get("duration_mode") or "").strip().lower()
    if not mode:
        return None, bool(default_rest_of_day)
    if mode in {"rest_of_day", "day", "resto_del_dia"}:
        return None, True
    if mode != "minutes":
        raise ValueError(
            "Duración inválida. Usa 'minutes' o 'rest_of_day'."
        )
    raw = payload.get("minutes")
    if raw is None or isinstance(raw, bool):
        raise ValueError("Indica la cantidad de minutos.")
    try:
        minutes = int(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError("Los minutos deben ser un número entero.") from exc
    if minutes < 1 or minutes > 1440:
        raise ValueError("Los minutos deben estar entre 1 y 1440.")
    return minutes, False


@dataclass
class UnblockJob:
    """Estado en memoria de un desbloqueo con barra de progreso."""

    job_id: str
    status: str = "running"
    percent: int = 2
    message: str = "Iniciando desbloqueo verificado…"
    phase: str = "preparando"
    band: str | None = None
    bands: dict[str, str] = field(
        default_factory=lambda: {
            "2.4G": "pending",
            "5G": "pending",
            "auditoria": "pending",
        }
    )
    steps: list[dict[str, Any]] = field(default_factory=list)
    result: dict[str, Any] | None = None
    error: str | None = None
    error_code: int = 500
    created_at: float = field(default_factory=time.monotonic)
    updated_at: float = field(default_factory=time.monotonic)

    def to_dict(self) -> dict[str, Any]:
        return {
            "job_id": self.job_id,
            "status": self.status,
            "percent": self.percent,
            "message": self.message,
            "phase": self.phase,
            "band": self.band,
            "bands": dict(self.bands),
            "steps": list(self.steps),
            "result": self.result,
            "error": self.error,
            "error_code": self.error_code,
        }


class UnblockJobManager:
    """Ejecuta los desbloqueos en segundo plano y expone su progreso."""

    MAX_JOB_AGE_SECONDS = 15 * 60

    def __init__(self, service: AutomationService):
        self.service = service
        self._lock = threading.Lock()
        self._jobs: dict[str, UnblockJob] = {}

    def _cleanup_locked(self) -> None:
        cutoff = time.monotonic() - self.MAX_JOB_AGE_SECONDS
        for job_id, job in list(self._jobs.items()):
            if job.status != "running" and job.updated_at < cutoff:
                self._jobs.pop(job_id, None)

    def start(
        self,
        *,
        actor,
        reason: str | None,
        duration_minutes: int | None,
        until_end_of_day: bool,
        device_keys: list[str] | None,
    ) -> UnblockJob:
        with self._lock:
            self._cleanup_locked()
            if any(
                job.status == "running" for job in self._jobs.values()
            ):
                raise RuntimeError(
                    "Ya hay un desbloqueo en curso. Espera a que termine."
                )
            job = UnblockJob(job_id=uuid4().hex)
            job.steps.append(
                {
                    "percent": job.percent,
                    "message": job.message,
                    "phase": job.phase,
                }
            )
            self._jobs[job.job_id] = job

        thread = threading.Thread(
            target=self._run,
            args=(
                job.job_id,
                actor,
                reason,
                duration_minutes,
                until_end_of_day,
                device_keys,
            ),
            name=f"unblock-{job.job_id[:8]}",
            daemon=True,
        )
        thread.start()
        return job

    def get(self, job_id: str) -> UnblockJob | None:
        with self._lock:
            self._cleanup_locked()
            return self._jobs.get(job_id)

    def _update_progress(self, job_id: str, event: dict[str, Any]) -> None:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None or job.status != "running":
                return
            job.percent = max(
                job.percent, int(event.get("percent", job.percent))
            )
            message = str(event.get("message") or "").strip()
            if message:
                job.message = message
            job.phase = str(event.get("phase") or job.phase)
            band = event.get("band")
            if band in ("2.4G", "5G"):
                job.band = band
                band_state = event.get("band_state")
                if band_state:
                    job.bands[band] = str(band_state)
            if job.phase in {"guardando", "completado"}:
                job.bands["auditoria"] = (
                    "verified" if job.phase == "completado" else "working"
                )
            if message and (
                not job.steps or job.steps[-1].get("message") != message
            ):
                job.steps.append(
                    {
                        "percent": job.percent,
                        "message": message,
                        "phase": job.phase,
                        "band": job.band,
                    }
                )
                if len(job.steps) > 14:
                    job.steps = job.steps[-14:]
            job.updated_at = time.monotonic()

    def _run(
        self,
        job_id: str,
        actor,
        reason: str | None,
        duration_minutes: int | None,
        until_end_of_day: bool,
        device_keys: list[str] | None,
    ) -> None:
        try:
            result = self.service.unblock_for_day(
                actor,
                reason=reason,
                duration_minutes=duration_minutes,
                until_end_of_day=until_end_of_day,
                device_keys=device_keys,
                progress=lambda event: self._update_progress(job_id, event),
            )
            with self._lock:
                job = self._jobs.get(job_id)
                if job is None:
                    return
                job.status = "success"
                job.percent = 100
                job.phase = "completado"
                job.bands["2.4G"] = "verified"
                job.bands["5G"] = "verified"
                job.bands["auditoria"] = "verified"
                job.message = (
                    result.get("message")
                    or "Desbloqueo completado y verificado."
                )
                job.result = result
                job.updated_at = time.monotonic()
        except ValueError as exc:
            self._fail(job_id, str(exc), 400, "validación")
        except RouterError as exc:
            self._fail(
                job_id,
                f"No se pudo levantar el bloqueo en el router: {exc}",
                502,
                "router",
            )
        except Exception:
            LOGGER.exception("Error inesperado en el desbloqueo en segundo plano.")
            self._fail(
                job_id,
                "Error inesperado al levantar el bloqueo. Revisa los logs.",
                500,
                "error",
            )

    def _fail(
        self, job_id: str, message: str, error_code: int, phase: str
    ) -> None:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return
            job.status = "error"
            job.percent = 100
            job.phase = "error"
            job.message = message
            job.error = message
            job.error_code = error_code
            current_band = job.band
            if current_band in ("2.4G", "5G") and job.bands.get(
                current_band
            ) not in {"verified", "error"}:
                job.bands[current_band] = phase
            job.bands["auditoria"] = "error"
            job.steps.append(
                {
                    "percent": 100,
                    "message": message,
                    "phase": "error",
                }
            )
            job.updated_at = time.monotonic()


def create_app(service: AutomationService, config: AppConfig) -> Flask:
    app = Flask(__name__, template_folder="templates", static_folder="static")
    app.secret_key = config.secret_key
    app.config.update(
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        PERMANENT_SESSION_LIFETIME=timedelta(hours=12),
    )
    unblock_jobs = UnblockJobManager(service)

    @app.before_request
    def require_auth() -> Any:
        if request.endpoint in {
            "login",
            "static",
            "healthz",
            "api_public_status",
        }:
            return None
        if not config.dashboard_pin:
            return None
        if session.get("authenticated"):
            return None
        if request.path.startswith("/api/"):
            return jsonify({"ok": False, "error": "No autorizado."}), 401
        return redirect(url_for("login", next=request.path))

    @app.route("/login", methods=["GET", "POST"])
    def login() -> Any:
        if not config.dashboard_pin:
            return redirect(url_for("dashboard"))
        error = None
        if request.method == "POST":
            pin = (request.form.get("pin") or "").strip()
            if hmac.compare_digest(pin, config.dashboard_pin):
                session.clear()
                session["authenticated"] = True
                session.permanent = True
                return redirect(_safe_next(request.args.get("next")))
            error = "PIN incorrecto."
            LOGGER.warning(
                "Intento de acceso al dashboard con PIN incorrecto desde %s.",
                request.remote_addr,
            )
        return render_template("login.html", error=error)

    @app.route("/logout")
    def logout() -> Any:
        session.clear()
        return redirect(url_for("login"))

    @app.route("/healthz")
    def healthz() -> Any:
        return jsonify({"ok": True})

    @app.route("/api/public-status")
    def api_public_status() -> Any:
        """Estado visible sin PIN: bloqueos actuales y agenda del día."""
        return jsonify(
            {
                "ok": True,
                "schedule": service.get_public_schedule(service.now_utc()),
            }
        )

    @app.route("/")
    def dashboard() -> Any:
        current = service.config
        return render_template(
            "index.html",
            pin_enabled=bool(config.dashboard_pin),
            timezone=current.timezone_name,
            check_interval_minutes=current.check_interval_minutes,
            block_duration_hours=current.block_duration_hours,
            block_duration_minutes=int(round(current.block_duration_hours * 60)),
            devices=current.devices,
        )

    @app.route("/api/dashboard")
    def api_dashboard() -> Any:
        now = service.now_utc()
        status = service.get_status(now)
        database = service.db
        current = service.config

        daily = database.daily_event_counts(
            days=14, tz=current.timezone, now=now
        )
        reasons = database.end_reason_counts(days=30, now=now)
        reasons["labels"] = [
            REASON_LABELS.get(label, label) for label in reasons["labels"]
        ]
        actors = database.top_actors(days=30, now=now)

        recent_events = [
            service.serialize_event(event)
            for event in database.recent_events(60)
        ]
        recent_blocks = [
            service.serialize_block(block, now)
            for block in database.recent_blocks(20)
        ]
        counts = database.counts_summary()
        parental = service.get_parental_status(now)
        mac_management = service.get_mac_management(None, now)
        schedule = service.get_schedule(now)

        return jsonify(
            {
                "ok": True,
                "status": status,
                "schedule": schedule,
                "charts": {
                    "daily": daily,
                    "reasons": reasons,
                    "actors": actors,
                },
                "parental": parental,
                "mac_management": mac_management,
                "recent_events": recent_events,
                "recent_blocks": recent_blocks,
                "counts": counts,
                "meta": {
                    "timezone": current.timezone_name,
                    "check_interval_minutes": current.check_interval_minutes,
                    "block_duration_hours": current.block_duration_hours,
                    "block_duration_minutes": int(
                        round(current.block_duration_hours * 60)
                    ),
                    "target_device": current.target_device,
                    "target_name": current.target.name,
                    "target_mac": current.target.mac_normalized,
                    "dashboard_pin_enabled": bool(config.dashboard_pin),
                },
            }
        )

    @app.route("/api/status")
    def api_status() -> Any:
        return jsonify({"ok": True, "status": service.get_status()})

    @app.route("/api/connectivity")
    def api_connectivity() -> Any:
        try:
            devices, both_connected = service.get_connected_devices()
            return jsonify(
                {
                    "ok": True,
                    "both_connected": both_connected,
                    "devices": devices,
                    "checked_at_local": service.format_local(service.now_utc()),
                }
            )
        except RouterError as exc:
            LOGGER.exception("Fallo del router consultando conectividad.")
            return (
                jsonify(
                    {
                        "ok": False,
                        "error": f"No se pudo consultar el router: {exc}",
                    }
                ),
                502,
            )

    @app.route("/api/block-now", methods=["POST"])
    def api_block_now() -> Any:
        payload = request.get_json(silent=True) or {}
        actor_name = str(payload.get("actor") or "").strip()
        reason = str(payload.get("reason") or "").strip() or None
        if not actor_name:
            return (
                jsonify(
                    {
                        "ok": False,
                        "error": "Debes indicar tu nombre para registrar el bloqueo.",
                    }
                ),
                400,
            )
        try:
            duration_minutes, until_end_of_day = _parse_duration(
                payload, default_rest_of_day=False
            )
            device_keys = _parse_device_keys(payload)
            actor = _actor_from_request(actor_name, service.config)
            result = service.manual_block(
                actor,
                reason=reason,
                duration_minutes=duration_minutes,
                until_end_of_day=until_end_of_day,
                device_keys=device_keys,
            )
            LOGGER.info(
                "Bloqueo manual desde dashboard por %s (%s / %s).",
                actor.name,
                actor.ip,
                actor.mac,
            )
            return jsonify(result)
        except ValueError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400
        except RouterError as exc:
            LOGGER.exception("Fallo del router al bloquear manualmente.")
            return (
                jsonify(
                    {
                        "ok": False,
                        "error": f"No se pudo bloquear en el router: {exc}",
                    }
                ),
                502,
            )
        except Exception:
            LOGGER.exception("Error inesperado en el bloqueo manual.")
            return (
                jsonify(
                    {
                        "ok": False,
                        "error": "Error inesperado al bloquear. Revisa los logs.",
                    }
                ),
                500,
            )

    @app.route("/api/unblock", methods=["POST"])
    @app.route("/api/unblock-day", methods=["POST"])
    def api_unblock() -> Any:
        payload = request.get_json(silent=True) or {}
        actor_name = str(payload.get("actor") or "").strip()
        reason = str(payload.get("reason") or "").strip() or None
        if not actor_name:
            return (
                jsonify(
                    {
                        "ok": False,
                        "error": "Debes indicar tu nombre para registrar quién levanta el bloqueo.",
                    }
                ),
                400,
            )
        try:
            duration_minutes, until_end_of_day = _parse_duration(
                payload, default_rest_of_day=True
            )
            device_keys = _parse_device_keys(payload)
            actor = _actor_from_request(actor_name, service.config)
            if _as_bool(payload.get("async"), False):
                job = unblock_jobs.start(
                    actor=actor,
                    reason=reason,
                    duration_minutes=duration_minutes,
                    until_end_of_day=until_end_of_day,
                    device_keys=device_keys,
                )
                LOGGER.info(
                    "Desbloqueo manual en segundo plano iniciado por %s "
                    "(job %s).",
                    actor.name,
                    job.job_id,
                )
                return jsonify({"ok": True, "job": job.to_dict()}), 202
            result = service.unblock_for_day(
                actor,
                reason=reason,
                duration_minutes=duration_minutes,
                until_end_of_day=until_end_of_day,
                device_keys=device_keys,
            )
            LOGGER.info(
                "Desbloqueo manual desde dashboard por %s (%s / %s).",
                actor.name,
                actor.ip,
                actor.mac,
            )
            return jsonify(result)
        except ValueError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400
        except RuntimeError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 409
        except RouterError as exc:
            LOGGER.exception("Fallo del router al desbloquear manualmente.")
            return (
                jsonify(
                    {
                        "ok": False,
                        "error": f"No se pudo levantar el bloqueo en el router: {exc}",
                    }
                ),
                502,
            )
        except Exception:
            LOGGER.exception("Error inesperado en el desbloqueo manual.")
            return (
                jsonify(
                    {
                        "ok": False,
                        "error": "Error inesperado al levantar el bloqueo. Revisa los logs.",
                    }
                ),
                500,
            )

    @app.route("/api/unblock/jobs/<job_id>", methods=["GET"])
    def api_unblock_job(job_id: str) -> Any:
        job = unblock_jobs.get(job_id)
        if job is None:
            return (
                jsonify(
                    {
                        "ok": False,
                        "error": "El trabajo de desbloqueo no existe o expiró.",
                    }
                ),
                404,
            )
        return jsonify({"ok": True, "job": job.to_dict()})

    @app.route("/api/block/<int:block_id>/edit", methods=["POST"])
    def api_edit_block(block_id: int) -> Any:
        payload = request.get_json(silent=True) or {}
        try:
            actor = _require_actor(payload, service.config)
            raw_minutes = payload.get("minutes")
            minutes = None
            if raw_minutes not in (None, ""):
                minutes = int(raw_minutes)
            result = service.edit_active_block(
                actor,
                block_id=block_id,
                mode=str(payload.get("mode") or "").strip().lower(),
                reason=str(payload.get("reason") or "").strip() or None,
                duration_minutes=minutes,
                end_at_local=str(payload.get("end_at_local") or "").strip() or None,
            )
            return jsonify(result)
        except ValueError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400
        except RouterError as exc:
            LOGGER.exception("Fallo del router al editar el bloqueo.")
            return (
                jsonify({"ok": False, "error": f"No se pudo editar el bloqueo: {exc}"}),
                502,
            )
        except Exception:
            LOGGER.exception("Error inesperado al editar el bloqueo.")
            return (
                jsonify(
                    {"ok": False, "error": "Error inesperado al editar el bloqueo."}
                ),
                500,
            )

    @app.route("/api/devices", methods=["GET"])
    def api_devices() -> Any:
        return jsonify({"ok": True, "devices": service.list_devices()})

    @app.route("/api/devices/discover")
    def api_devices_discover() -> Any:
        try:
            result = service.discover_devices()
            return jsonify({"ok": True, **result})
        except RouterError as exc:
            LOGGER.exception("Fallo del router descubriendo dispositivos.")
            return (
                jsonify(
                    {
                        "ok": False,
                        "error": f"No se pudo consultar el router: {exc}",
                    }
                ),
                502,
            )
        except Exception:
            LOGGER.exception("Error inesperado descubriendo dispositivos.")
            return (
                jsonify(
                    {"ok": False, "error": "Error inesperado buscando dispositivos."}
                ),
                500,
            )

    @app.route("/api/devices", methods=["POST"])
    def api_devices_create() -> Any:
        payload = request.get_json(silent=True) or {}
        try:
            actor = _require_actor(payload, service.config)
            device = service.add_device(
                actor,
                name=str(payload.get("name") or ""),
                mac=str(payload.get("mac") or ""),
            )
            return jsonify(
                {
                    "ok": True,
                    "device": device,
                    "message": f"Dispositivo {device['name']} agregado.",
                }
            )
        except ValueError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400
        except Exception:
            LOGGER.exception("Error inesperado agregando dispositivo.")
            return (
                jsonify({"ok": False, "error": "Error inesperado agregando dispositivo."}),
                500,
            )

    @app.route("/api/devices/<device_key>", methods=["PUT"])
    def api_devices_update(device_key: str) -> Any:
        payload = request.get_json(silent=True) or {}
        try:
            actor = _require_actor(payload, service.config)
            device = service.update_device(
                actor,
                device_key=device_key,
                name=str(payload.get("name") or ""),
            )
            return jsonify(
                {
                    "ok": True,
                    "device": device,
                    "message": f"Dispositivo {device['name']} actualizado.",
                }
            )
        except ValueError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400
        except Exception:
            LOGGER.exception("Error inesperado actualizando dispositivo.")
            return (
                jsonify(
                    {"ok": False, "error": "Error inesperado actualizando dispositivo."}
                ),
                500,
            )

    @app.route("/api/devices/<device_key>", methods=["DELETE"])
    def api_devices_delete(device_key: str) -> Any:
        payload = request.get_json(silent=True) or {}
        try:
            actor = _require_actor(payload, service.config)
            return jsonify(service.delete_device(actor, device_key=device_key))
        except ValueError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400
        except Exception:
            LOGGER.exception("Error inesperado eliminando dispositivo.")
            return (
                jsonify(
                    {"ok": False, "error": "Error inesperado eliminando dispositivo."}
                ),
                500,
            )

    @app.route("/api/devices/<device_key>/mac", methods=["GET"])
    def api_device_mac_management(device_key: str) -> Any:
        try:
            result = service.get_mac_management(device_key)
            return jsonify({"ok": True, **result})
        except ValueError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400
        except Exception:
            LOGGER.exception("Error inesperado leyendo el historial de MAC.")
            return (
                jsonify(
                    {"ok": False, "error": "Error inesperado leyendo el historial."}
                ),
                500,
            )

    @app.route("/api/devices/<device_key>/mac-candidates")
    def api_mac_candidates(device_key: str) -> Any:
        try:
            result = service.find_mac_candidates(device_key)
            return jsonify({"ok": True, **result})
        except ValueError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400
        except RouterError as exc:
            LOGGER.exception("Fallo del router buscando la MAC de la tablet.")
            return (
                jsonify(
                    {
                        "ok": False,
                        "error": f"No se pudo consultar el router: {exc}",
                    }
                ),
                502,
            )
        except Exception:
            LOGGER.exception("Error inesperado buscando candidatos de MAC.")
            return (
                jsonify(
                    {"ok": False, "error": "Error inesperado buscando la MAC."}
                ),
                500,
            )

    @app.route("/api/devices/<device_key>/mac", methods=["POST"])
    def api_update_device_mac(device_key: str) -> Any:
        payload = request.get_json(silent=True) or {}
        try:
            actor = _require_actor(payload, service.config)
            result = service.update_device_mac(
                actor,
                device_key=device_key,
                new_mac=str(payload.get("mac") or "").strip(),
                detected_name=str(payload.get("detected_name") or "").strip()
                or None,
                detected_ip=str(payload.get("detected_ip") or "").strip() or None,
                reason=str(payload.get("reason") or "").strip() or None,
            )
            return jsonify(result)
        except ValueError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400
        except RouterError as exc:
            LOGGER.exception("Fallo del router actualizando la MAC.")
            return (
                jsonify({"ok": False, "error": f"No se pudo actualizar la MAC: {exc}"}),
                502,
            )
        except Exception:
            LOGGER.exception("Error inesperado actualizando la MAC.")
            return (
                jsonify(
                    {"ok": False, "error": "Error inesperado actualizando la MAC."}
                ),
                500,
            )

    @app.route("/api/parental", methods=["GET"])
    def api_parental() -> Any:
        return jsonify({"ok": True, **service.get_parental_status()})

    @app.route("/api/parental/rules", methods=["POST"])
    def api_parental_create() -> Any:
        payload = request.get_json(silent=True) or {}
        try:
            actor = _require_actor(payload, service.config)
            raw_devices = payload.get("device_keys")
            if raw_devices is None:
                raw_devices = [payload.get("device_key")]
            if isinstance(raw_devices, str):
                raw_devices = [raw_devices]
            if not isinstance(raw_devices, (list, tuple)):
                raise ValueError("device_keys debe ser una lista de dispositivos.")
            rules = service.create_parental_rules(
                actor,
                device_keys=[str(key) for key in raw_devices if key],
                name=str(payload.get("name") or ""),
                days=payload.get("days") or [],
                start_minute=payload.get("start_minute"),
                end_minute=payload.get("end_minute"),
                enabled=_as_bool(payload.get("enabled"), True),
            )
            return jsonify(
                {"ok": True, "rule": rules[0], "rules": rules, "count": len(rules)}
            )
        except ValueError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400
        except RouterError as exc:
            LOGGER.exception("Fallo del router al crear regla parental.")
            return (
                jsonify(
                    {
                        "ok": False,
                        "error": f"La regla se guardó, pero el router falló: {exc}",
                    }
                ),
                502,
            )
        except Exception:
            LOGGER.exception("Error inesperado creando regla parental.")
            return (
                jsonify(
                    {"ok": False, "error": "Error inesperado creando la regla."}
                ),
                500,
            )

    @app.route("/api/parental/rules/<int:rule_id>", methods=["PUT"])
    def api_parental_update(rule_id: int) -> Any:
        payload = request.get_json(silent=True) or {}
        try:
            actor = _require_actor(payload, service.config)
            result = service.update_parental_rule(
                actor,
                rule_id,
                device_key=str(payload.get("device_key") or ""),
                name=str(payload.get("name") or ""),
                days=payload.get("days") or [],
                start_minute=payload.get("start_minute"),
                end_minute=payload.get("end_minute"),
                enabled=_as_bool(payload.get("enabled"), True),
            )
            return jsonify({"ok": True, "rule": result})
        except ValueError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400
        except RouterError as exc:
            LOGGER.exception("Fallo del router al actualizar regla parental.")
            return (
                jsonify(
                    {
                        "ok": False,
                        "error": f"La regla se actualizó, pero el router falló: {exc}",
                    }
                ),
                502,
            )
        except Exception:
            LOGGER.exception("Error inesperado actualizando regla parental.")
            return (
                jsonify(
                    {"ok": False, "error": "Error inesperado actualizando la regla."}
                ),
                500,
            )

    @app.route("/api/parental/rules/<int:rule_id>", methods=["DELETE"])
    def api_parental_delete(rule_id: int) -> Any:
        payload = request.get_json(silent=True) or {}
        try:
            actor = _require_actor(payload, service.config)
            return jsonify(service.delete_parental_rule(actor, rule_id))
        except ValueError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400
        except RouterError as exc:
            LOGGER.exception("Fallo del router al eliminar regla parental.")
            return (
                jsonify(
                    {
                        "ok": False,
                        "error": f"La regla se eliminó, pero el router falló: {exc}",
                    }
                ),
                502,
            )
        except Exception:
            LOGGER.exception("Error inesperado eliminando regla parental.")
            return (
                jsonify(
                    {"ok": False, "error": "Error inesperado eliminando la regla."}
                ),
                500,
            )

    @app.route("/api/parental/rules/<int:rule_id>/skip", methods=["POST"])
    def api_parental_skip(rule_id: int) -> Any:
        payload = request.get_json(silent=True) or {}
        try:
            actor = _require_actor(payload, service.config)
            result = service.set_parental_skip(
                actor,
                rule_id,
                _as_bool(payload.get("skip"), True),
                reason=str(payload.get("reason") or "").strip() or None,
            )
            return jsonify({"ok": True, "rule": result})
        except ValueError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400
        except RouterError as exc:
            LOGGER.exception("Fallo del router al omitir regla parental.")
            return (
                jsonify(
                    {
                        "ok": False,
                        "error": f"La regla se actualizó, pero el router falló: {exc}",
                    }
                ),
                502,
            )
        except Exception:
            LOGGER.exception("Error inesperado omitiendo regla parental.")
            return (
                jsonify(
                    {"ok": False, "error": "Error inesperado actualizando la regla."}
                ),
                500,
            )

    @app.route("/api/parental/groups/<group_key>", methods=["PUT"])
    def api_parental_group_update(group_key: str) -> Any:
        payload = request.get_json(silent=True) or {}
        try:
            actor = _require_actor(payload, service.config)
            raw_devices = payload.get("device_keys")
            device_keys = None
            if raw_devices is not None:
                if isinstance(raw_devices, str):
                    raw_devices = [raw_devices]
                if not isinstance(raw_devices, (list, tuple)):
                    raise ValueError("device_keys debe ser una lista de dispositivos.")
                device_keys = [str(key) for key in raw_devices if key]
            result = service.update_parental_group(
                actor,
                group_key,
                name=str(payload.get("name") or ""),
                days=payload.get("days") or [],
                start_minute=payload.get("start_minute"),
                end_minute=payload.get("end_minute"),
                enabled=_as_bool(payload.get("enabled"), True),
                device_keys=device_keys,
            )
            return jsonify({"ok": True, **result})
        except ValueError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400
        except RouterError as exc:
            LOGGER.exception("Fallo del router al actualizar regla parental agrupada.")
            return (
                jsonify(
                    {
                        "ok": False,
                        "error": f"La regla se actualizó, pero el router falló: {exc}",
                    }
                ),
                502,
            )
        except Exception:
            LOGGER.exception("Error inesperado actualizando regla parental agrupada.")
            return (
                jsonify(
                    {"ok": False, "error": "Error inesperado actualizando la regla."}
                ),
                500,
            )

    @app.route("/api/parental/groups/<group_key>", methods=["DELETE"])
    def api_parental_group_delete(group_key: str) -> Any:
        payload = request.get_json(silent=True) or {}
        try:
            actor = _require_actor(payload, service.config)
            return jsonify(service.delete_parental_group(actor, group_key))
        except ValueError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400
        except RouterError as exc:
            LOGGER.exception("Fallo del router al eliminar regla parental agrupada.")
            return (
                jsonify(
                    {
                        "ok": False,
                        "error": f"La regla se eliminó, pero el router falló: {exc}",
                    }
                ),
                502,
            )
        except Exception:
            LOGGER.exception("Error inesperado eliminando regla parental agrupada.")
            return (
                jsonify(
                    {"ok": False, "error": "Error inesperado eliminando la regla."}
                ),
                500,
            )

    @app.route("/api/parental/groups/<group_key>/skip", methods=["POST"])
    def api_parental_group_skip(group_key: str) -> Any:
        payload = request.get_json(silent=True) or {}
        try:
            actor = _require_actor(payload, service.config)
            result = service.set_parental_group_skip(
                actor,
                group_key,
                _as_bool(payload.get("skip"), True),
                reason=str(payload.get("reason") or "").strip() or None,
            )
            return jsonify({"ok": True, **result})
        except ValueError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400
        except RouterError as exc:
            LOGGER.exception("Fallo del router al omitir regla parental agrupada.")
            return (
                jsonify(
                    {
                        "ok": False,
                        "error": f"La regla se actualizó, pero el router falló: {exc}",
                    }
                ),
                502,
            )
        except Exception:
            LOGGER.exception("Error inesperado omitiendo regla parental agrupada.")
            return (
                jsonify(
                    {"ok": False, "error": "Error inesperado actualizando la regla."}
                ),
                500,
            )

    @app.route("/api/settings", methods=["GET"])
    def api_settings() -> Any:
        return jsonify({"ok": True, "settings": service.get_settings_payload()})

    @app.route("/api/settings", methods=["DELETE"])
    def api_settings_reset() -> Any:
        payload = request.get_json(silent=True) or {}
        try:
            actor = _require_actor(payload, service.config)
            return jsonify(service.reset_settings(actor))
        except ValueError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400
        except Exception:
            LOGGER.exception("Error inesperado restableciendo configuración.")
            return (
                jsonify(
                    {
                        "ok": False,
                        "error": "Error inesperado restableciendo configuración.",
                    }
                ),
                500,
            )

    @app.route("/api/settings", methods=["PUT"])
    def api_settings_update() -> Any:
        payload = request.get_json(silent=True) or {}
        try:
            actor = _require_actor(payload, service.config)
            raw_values = payload.get("values")
            if raw_values is None:
                raw_values = {
                    key: value
                    for key, value in payload.items()
                    if key not in {"actor"}
                }
            if not isinstance(raw_values, dict):
                raise ValueError("Los valores de configuración deben ser un objeto.")
            result = service.update_settings(actor, raw_values)
            LOGGER.info(
                "Configuración actualizada desde dashboard por %s (%s).",
                actor.name,
                actor.ip,
            )
            return jsonify({"ok": True, **result})
        except ValueError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400
        except Exception:
            LOGGER.exception("Error inesperado actualizando configuración.")
            return (
                jsonify(
                    {"ok": False, "error": "Error inesperado guardando configuración."}
                ),
                500,
            )

    @app.route("/api/parental/rules/<int:rule_id>/enabled", methods=["POST"])
    def api_parental_enabled(rule_id: int) -> Any:
        payload = request.get_json(silent=True) or {}
        try:
            actor = _require_actor(payload, service.config)
            result = service.set_parental_rule_enabled(
                actor,
                rule_id,
                _as_bool(payload.get("enabled"), True),
            )
            return jsonify({"ok": True, "rule": result})
        except ValueError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400
        except RouterError as exc:
            LOGGER.exception("Fallo del router al habilitar regla parental.")
            return (
                jsonify(
                    {
                        "ok": False,
                        "error": f"La regla se actualizó, pero el router falló: {exc}",
                    }
                ),
                502,
            )
        except Exception:
            LOGGER.exception("Error inesperado habilitando regla parental.")
            return (
                jsonify(
                    {"ok": False, "error": "Error inesperado actualizando la regla."}
                ),
                500,
            )

    return app
