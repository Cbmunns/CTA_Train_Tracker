"""Stdlib structured logging with strict CTA API-key redaction."""
from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path
import re

_KEY_RE = re.compile(r"([?&]key=)[^&\s\"']+", re.IGNORECASE)
logging.getLogger("cta").addHandler(logging.NullHandler())


def redact_secrets(text: str) -> str:
    return _KEY_RE.sub(r"\1***REDACTED***", text)


def _redact_arg(arg: object) -> object:
    if isinstance(arg, str):
        return redact_secrets(arg)
    if isinstance(arg, (bool, int, float)):
        return arg
    text = str(arg)
    return redact_secrets(text) if _KEY_RE.search(text) else arg


class RedactingFilter(logging.Filter):
    """Scrub API keys from record messages, args (incl. Exception objects), and exc_text."""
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
    """Scrub API keys from the fully formatted log line, including tracebacks."""
    def format(self, record: logging.LogRecord) -> str:
        return redact_secrets(super().format(record))


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(name if name == "cta" or name.startswith("cta.") else f"cta.{name}")


def configure_logging(verbose: bool = False, log_file: Path | None = None) -> logging.Logger:
    logger = logging.getLogger("cta")
    level = logging.DEBUG if verbose else logging.INFO
    logger.setLevel(level)
    for h in list(logger.handlers):
        logger.removeHandler(h)
        try:
            h.close()
        except Exception:
            pass
    fmt = RedactingFormatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s", "%Y-%m-%d %H:%M:%S")
    redactor = RedactingFilter()
    handlers: list[logging.Handler] = [logging.StreamHandler()]
    if log_file is not None:
        handlers.append(RotatingFileHandler(str(log_file), maxBytes=1_000_000, backupCount=3, encoding="utf-8"))
    for h in handlers:
        h.setLevel(level)
        h.setFormatter(fmt)
        h.addFilter(redactor)
        logger.addHandler(h)
    logger.propagate = False
    return logger
