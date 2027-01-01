"""Stdlib structured logging setup with strict API-key redaction.

Provides a shared ``cta`` logger hierarchy so API errors, rate-limit blocks,
mode switches, stale-fetch drops, and novel bunching events are cleanly recorded
without ever writing API keys or secrets to stderr or log files.
"""

from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path
import re
from typing import Optional

_KEY_QUERY_RE = re.compile(r"([?&]key=)[^&\s\"']+", re.IGNORECASE)

# Attach NullHandler by default so library/test usage stays quiet until configure_logging() is called.
logging.getLogger("cta").addHandler(logging.NullHandler())


def redact_secrets(text: str) -> str:
    """Scrub any CTA API ``key=...`` query parameter from log messages."""
    return _KEY_QUERY_RE.sub(r"\1***REDACTED***", text)


def _redact_arg(arg: object) -> object:
    """Redact API keys from string or non-numeric log arguments safely."""
    if isinstance(arg, str):
        return redact_secrets(arg)
    if isinstance(arg, (bool, int, float)):
        return arg
    text = str(arg)
    if _KEY_QUERY_RE.search(text):
        return redact_secrets(text)
    return arg


class RedactingFilter(logging.Filter):
    """Logging filter that guarantees API key query parameters never appear in logs."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = redact_secrets(record.msg)
        if record.args:
            if isinstance(record.args, tuple):
                record.args = tuple(_redact_arg(a) for a in record.args)
            elif isinstance(record.args, dict):
                record.args = {k: _redact_arg(v) for k, v in record.args.items()}
            else:
                record.args = _redact_arg(record.args)
        if isinstance(record.exc_text, str):
            record.exc_text = redact_secrets(record.exc_text)
        return True


class RedactingFormatter(logging.Formatter):
    """Formatter that redacts API keys from the complete rendered record, including tracebacks."""

    def format(self, record: logging.LogRecord) -> str:
        return redact_secrets(super().format(record))


def get_logger(name: str) -> logging.Logger:
    """Return a child logger under the ``cta`` namespace."""
    full_name = name if name.startswith("cta.") or name == "cta" else f"cta.{name}"
    return logging.getLogger(full_name)


def configure_logging(
    verbose: bool = False,
    log_file: Optional[Path] = None,
) -> logging.Logger:
    """Configure the root ``cta`` logger using Python stdlib handlers only."""
    logger = logging.getLogger("cta")
    level = logging.DEBUG if verbose else logging.INFO
    logger.setLevel(level)

    # Avoid duplicating handlers if called repeatedly.
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        try:
            handler.close()
        except Exception:
            pass

    fmt = RedactingFormatter(
        "%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    redactor = RedactingFilter()

    stream_handler = logging.StreamHandler()
    stream_handler.setLevel(level)
    stream_handler.setFormatter(fmt)
    stream_handler.addFilter(redactor)
    logger.addHandler(stream_handler)

    if log_file is not None:
        file_handler = RotatingFileHandler(
            str(log_file),
            maxBytes=1_000_000,
            backupCount=3,
            encoding="utf-8",
        )
        file_handler.setLevel(level)
        file_handler.setFormatter(fmt)
        file_handler.addFilter(redactor)
        logger.addHandler(file_handler)

    logger.propagate = False
    return logger
