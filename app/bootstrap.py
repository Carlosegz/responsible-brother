"""Construcción de dependencias compartida por la web y los scripts CLI."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from logging.handlers import RotatingFileHandler
from pathlib import Path

from .config import AppConfig, load_app_config
from .db import Database
from .router import RouterClient
from .service import AutomationService


def configure_logging(config: AppConfig) -> None:
    config.log_path.parent.mkdir(parents=True, exist_ok=True)
    root = logging.getLogger()
    level = getattr(logging, config.log_level.upper(), logging.INFO)
    root.setLevel(level)

    formatter = logging.Formatter(
        "%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    existing_names = {handler.get_name() for handler in root.handlers}
    if "audit_file" not in existing_names:
        file_handler = RotatingFileHandler(
            config.log_path,
            maxBytes=5 * 1024 * 1024,
            backupCount=5,
            encoding="utf-8",
        )
        file_handler.set_name("audit_file")
        file_handler.setFormatter(formatter)
        root.addHandler(file_handler)

    if "audit_console" not in existing_names:
        console_handler = logging.StreamHandler()
        console_handler.set_name("audit_console")
        console_handler.setFormatter(formatter)
        root.addHandler(console_handler)

    logging.getLogger("urllib3").setLevel(logging.WARNING)
    logging.getLogger("werkzeug").setLevel(logging.WARNING)


@dataclass
class AppContext:
    config: AppConfig
    db: Database
    router: RouterClient
    service: AutomationService


def build_context(
    config_path: str | Path | None = None,
    env_path: str | Path | None = None,
    *,
    setup_logging: bool = True,
) -> AppContext:
    config = load_app_config(config_path=config_path, env_path=env_path)
    if setup_logging:
        configure_logging(config)

    database = Database(config.db_path)
    database.init_schema()

    router = RouterClient(
        config.router_base_url,
        config.router_password,
        verify_tls=config.router_verify_tls,
        timeout=config.router_timeout_seconds,
    )
    service = AutomationService(config, database, router)
    return AppContext(
        config=config,
        db=database,
        router=router,
        service=service,
    )
