"""
Application logging configuration for SURAKSHA Smart PPE.

Keeps logging configuration in one place so individual modules only need:

    logger = logging.getLogger(__name__)
"""

from __future__ import annotations

import logging
import logging.handlers
from contextvars import ContextVar
from pathlib import Path
import re
from threading import Lock


LOG_DIR = Path(__file__).resolve().parents[3] / "logs"
LOG_DIR.mkdir(parents=True, exist_ok=True)

LOG_FILE = LOG_DIR / "suraksha.log"

LOG_FORMAT = (
    "%(asctime)s | %(levelname)s | %(name)s | "
    "%(filename)s:%(lineno)d | %(message)s"
)

DATE_FORMAT = "%Y-%m-%d %H:%M:%S"
session_id_var: ContextVar[str] = ContextVar("session_id", default="system")
_session_log_lock = Lock()


def log_session_event(message: str, *args) -> None:
    session_id = re.sub(r"[^A-Za-z0-9_.-]", "_", session_id_var.get())[:100] or "unknown"
    rendered = message % args if args else message
    line = f"{logging.Formatter().formatTime(logging.makeLogRecord({}), DATE_FORMAT)} | session={session_id} | {rendered}\n"
    session_dir = LOG_DIR / "sessions"
    session_dir.mkdir(parents=True, exist_ok=True)
    with _session_log_lock:
        with (session_dir / f"{session_id}.log").open("a", encoding="utf-8") as log_file:
            log_file.write(line)


def configure_logging() -> None:
    """
    Configure application-wide logging.

    Logs are written to:
        server/logs/suraksha.log

    and also displayed in the terminal.
    """

    root_logger = logging.getLogger()

    # Avoid adding duplicate handlers when uvicorn --reload
    # or application startup initializes logging more than once.
    if getattr(root_logger, "_suraksha_configured", False):
        return

    root_logger.setLevel(logging.INFO)

    formatter = logging.Formatter(
        LOG_FORMAT,
        datefmt=DATE_FORMAT,
    )

    # Console logging
    console_handler = logging.StreamHandler()
    console_handler.setLevel(logging.INFO)
    console_handler.setFormatter(formatter)

    # Rotating file logging
    file_handler = logging.handlers.RotatingFileHandler(
        LOG_FILE,
        maxBytes=10 * 1024 * 1024,
        backupCount=5,
        encoding="utf-8",
    )
    file_handler.setLevel(logging.INFO)
    file_handler.setFormatter(formatter)

    root_logger.addHandler(console_handler)
    root_logger.addHandler(file_handler)

    root_logger._suraksha_configured = True

    root_logger.info(
        "SURAKSHA logging initialized | log_file=%s",
        LOG_FILE,
    )

