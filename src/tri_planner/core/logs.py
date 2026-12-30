"""Logs record what ran and whether it worked, never values: heart rate, weight, intake, locations or keys."""

from __future__ import annotations

import logging
import traceback


def describe_failure(e: BaseException) -> str:
    """An exception for the log: its type and where it was raised, without its message, which can carry the
    values it failed on (a heart rate, a weight, coordinates in a URL, a key)."""
    frames = "".join(traceback.format_tb(e.__traceback__)).rstrip()
    return f"{type(e).__name__}\n{frames}" if frames else type(e).__name__


class PathOnly(logging.Filter):
    """Drops the query string from access log lines: queries can carry settings values or error messages."""

    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        if isinstance(args, tuple) and len(args) == 5 and isinstance(args[2], str) and "?" in args[2]:
            record.args = (args[0], args[1], args[2].split("?", 1)[0], args[3], args[4])
        return True


class NoExceptionMessages(logging.Filter):
    """Logs an exception as its type and traceback only: the message can carry the values it failed on."""

    def filter(self, record: logging.LogRecord) -> bool:
        if record.exc_info and record.exc_info[1] is not None:
            record.msg = f"{record.getMessage()}: {describe_failure(record.exc_info[1])}"
            record.args = None
            record.exc_info = None
            record.exc_text = None
        return True


# Libraries that log request URLs and parameters at INFO or DEBUG.
QUIET_LOGGERS = ("garmin_personal_api", "urllib3", "httpx", "httpcore", "httpx2", "httpcore2")


def _add(logger: str, kind: type[logging.Filter]) -> None:
    target = logging.getLogger(logger)
    if not any(isinstance(f, kind) for f in target.filters):
        target.addFilter(kind())


def quiet_logs() -> None:
    """Strip query strings from access logs, exception messages from server errors, and quiet the HTTP clients."""
    _add("uvicorn.access", PathOnly)
    _add("uvicorn.error", NoExceptionMessages)
    for name in QUIET_LOGGERS:
        logging.getLogger(name).setLevel(logging.WARNING)
