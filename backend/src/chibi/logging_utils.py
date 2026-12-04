"""Centralized secret redaction and safe third-party HTTP logging configuration.

Prevents API keys, operator tokens, authorization headers, session cookies, and
sensitive query parameters (e.g. Helius `?api-key=...`) from appearing in logs.
"""

from __future__ import annotations

import logging
import re
from typing import Iterable, Optional

from chibi.config import TerminalConfig

# Query parameters whose values must never be logged
_SENSITIVE_QUERY_RE = re.compile(
    r"(?i)([?&](?:api[-_]?key|apikey|x-api-key|token|access_token|auth|secret|password|key)=)([^&\s'\"<>]+)"
)

# HTTP headers and cookie values whose contents must never be logged
_SENSITIVE_HEADER_RE = re.compile(
    r"(?i)((?:authorization|x-api-key|x-terminal-user-token|cookie|set-cookie)\s*[:=]\s*)(?:bearer\s+)?([^\s,;'\"]+)"
)

# Named session cookies
_SESSION_COOKIE_RE = re.compile(
    r"(?i)(chibi_operator_session=)([^;\s'\"]+)"
)

# Standalone Bearer tokens in prose/logs
_BEARER_RE = re.compile(
    r"(?i)(bearer\s+)([A-Za-z0-9._~+/=-]{6,})"
)


def redact_secrets(text: str, extra_secrets: Iterable[str] = ()) -> str:
    """Scrub sensitive query params, auth headers, cookies, and known secret literals."""
    if not text:
        return text
    out = _SENSITIVE_QUERY_RE.sub(r"\1[REDACTED]", text)
    out = _SENSITIVE_HEADER_RE.sub(r"\1[REDACTED]", out)
    out = _SESSION_COOKIE_RE.sub(r"\1[REDACTED]", out)
    out = _BEARER_RE.sub(r"\1[REDACTED]", out)
    for secret in extra_secrets:
        s = (secret or "").strip()
        if len(s) >= 6 and s in out:
            out = out.replace(s, "[REDACTED]")
    return out


class SecretRedactingFilter(logging.Filter):
    """Logging filter that redacts secrets from formatted log messages and exception text."""

    def __init__(self, extra_secrets: Iterable[str] = ()) -> None:
        super().__init__()
        self._secrets: tuple[str, ...] = tuple(
            sorted(
                {s.strip() for s in extra_secrets if isinstance(s, str) and len(s.strip()) >= 6},
                key=len,
                reverse=True,
            )
        )

    def update_secrets(self, extra_secrets: Iterable[str]) -> None:
        merged = set(self._secrets)
        for s in extra_secrets:
            if isinstance(s, str) and len(s.strip()) >= 6:
                merged.add(s.strip())
        self._secrets = tuple(sorted(merged, key=len, reverse=True))

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            rendered = record.getMessage()
            redacted = redact_secrets(rendered, self._secrets)
            if redacted != rendered:
                record.msg = redacted
                record.args = ()
            if record.exc_text:
                record.exc_text = redact_secrets(record.exc_text, self._secrets)
        except Exception:
            # Never break logging if a record has unusual formatting
            pass
        return True


_ACTIVE_FILTER: Optional[SecretRedactingFilter] = None


def _extract_config_secrets(config: Optional[TerminalConfig]) -> list[str]:
    if config is None:
        return []
    candidates = [
        config.HELIUS_API_KEY,
        config.HELIUS_AUTH_HEADER,
        config.BIRDEYE_API_KEY,
        config.JUPITER_API_KEY,
        config.TERMINAL_API_KEY,
        config.TERMINAL_OPERATOR_TOKEN,
    ]
    return [c.strip() for c in candidates if isinstance(c, str) and len(c.strip()) >= 6]


def configure_safe_logging(config: Optional[TerminalConfig] = None) -> SecretRedactingFilter:
    """Attach centralized secret redaction across loggers/handlers and suppress unsafe httpx INFO logs."""
    global _ACTIVE_FILTER
    secrets = _extract_config_secrets(config)
    if _ACTIVE_FILTER is None:
        _ACTIVE_FILTER = SecretRedactingFilter(secrets)
    else:
        _ACTIVE_FILTER.update_secrets(secrets)

    # Suppress httpx / httpcore INFO logs which dump full request URLs (including ?api-key=...)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)

    target_loggers = [
        logging.getLogger(),
        logging.getLogger("httpx"),
        logging.getLogger("httpcore"),
        logging.getLogger("uvicorn"),
        logging.getLogger("uvicorn.access"),
        logging.getLogger("uvicorn.error"),
        logging.getLogger("chibi"),
    ]
    for lg in target_loggers:
        if _ACTIVE_FILTER not in lg.filters:
            lg.addFilter(_ACTIVE_FILTER)
        for handler in lg.handlers:
            if _ACTIVE_FILTER not in handler.filters:
                handler.addFilter(_ACTIVE_FILTER)

    return _ACTIVE_FILTER
