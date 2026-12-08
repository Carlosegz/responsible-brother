"""Dashboard web y API para auditoría y desbloqueo manual."""

from __future__ import annotations

import hmac
import logging
from datetime import timedelta
from typing import Any
from urllib.parse import urlparse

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
    "auto_expiry": "Expiración 2 h",
    "manual": "Manual",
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


def create_app(service: AutomationService, config: AppConfig) -> Flask:
    app = Flask(__name__, template_folder="templates", static_folder="static")
    app.secret_key = config.secret_key
    app.config.update(
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        PERMANENT_SESSION_LIFETIME=timedelta(hours=12),
    )

    @app.before_request
    def require_auth() -> Any:
        if request.endpoint in {"login", "static", "healthz"}:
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

    @app.route("/")
    def dashboard() -> Any:
        return render_template(
            "index.html",
            pin_enabled=bool(config.dashboard_pin),
            timezone=config.timezone_name,
            check_interval_minutes=config.check_interval_minutes,
            block_duration_hours=config.block_duration_hours,
            block_duration_minutes=int(round(config.block_duration_hours * 60)),
        )

    @app.route("/api/dashboard")
    def api_dashboard() -> Any:
        now = service.now_utc()
        status = service.get_status(now)
        database = service.db

        daily = database.daily_event_counts(
            days=14, tz=config.timezone, now=now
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

        return jsonify(
            {
                "ok": True,
                "status": status,
                "charts": {
                    "daily": daily,
                    "reasons": reasons,
                    "actors": actors,
                },
                "recent_events": recent_events,
                "recent_blocks": recent_blocks,
                "counts": counts,
                "meta": {
                    "timezone": config.timezone_name,
                    "check_interval_minutes": config.check_interval_minutes,
                    "block_duration_hours": config.block_duration_hours,
                    "block_duration_minutes": int(
                        round(config.block_duration_hours * 60)
                    ),
                    "target_device": config.target_device,
                    "target_name": config.target.name,
                    "target_mac": config.target.mac_normalized,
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
            actor = _actor_from_request(actor_name, config)
            result = service.manual_block(
                actor,
                reason=reason,
                duration_minutes=duration_minutes,
                until_end_of_day=until_end_of_day,
                require_both_connected=True,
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
            actor = _actor_from_request(actor_name, config)
            result = service.unblock_for_day(
                actor,
                reason=reason,
                duration_minutes=duration_minutes,
                until_end_of_day=until_end_of_day,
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

    return app
