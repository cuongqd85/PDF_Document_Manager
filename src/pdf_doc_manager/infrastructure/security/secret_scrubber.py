"""Multi-layer API key scrubber & logging formatter preventing secret leakage (v1.4.0 C6-C9)."""

from __future__ import annotations

import logging
import re
import sys
import threading
import urllib.parse
from typing import Iterable

_KNOWN_KEY_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"AIza[0-9A-Za-z_\-]{25,}"),
    re.compile(r"\bAQ\.[0-9A-Za-z_\-\.]{20,}"),
    re.compile(r"\bgsk_[0-9A-Za-z_\-]{20,}"),
    re.compile(r"\bsk-or-v1-[0-9a-fA-F]{32,}"),
    re.compile(r"\bsk-or-[0-9A-Za-z_\-]{20,}"),
    re.compile(r"\bsk-(?:proj-)?[0-9A-Za-z_\-]{20,}"),
    re.compile(r"\bgithub_pat_[0-9A-Za-z_]{20,}"),
    re.compile(r"\bgh[pousr]_[0-9A-Za-z]{20,}"),
    re.compile(r"dpapi:v1:[0-9A-Za-z_\-]{16,}"),
)

_CONTEXT_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?i)(authorization\s*[:=]\s*[\"']?bearer\s+)([^\s\"',;]+)"),
    re.compile(r"(?i)((?:x-goog-api-key|x-api-key|api[-_]?key)[\"']?\s*[:=]\s*[\"']?)([^\s\"',;&}]+)"),
    re.compile(r"(?i)([?&](?:key|api_key|access_token|token)=)([^&\s\"'#]+)"),
)

MIN_REGISTERED_SECRET_LEN = 16


def _mask_secret_token(raw: str) -> str:
    if len(raw) >= MIN_REGISTERED_SECRET_LEN:
        return f"[REDACTED***{raw[-4:]}]"
    return "[REDACTED]"


class SecretScrubber:
    """Thread-safe exact-secret registry + prefixed/contextual API key scrubber."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._exact: set[str] = set()
        self._exact_rx: re.Pattern[str] | None = None

    def register(self, secrets: Iterable[str | None]) -> None:
        """Register runtime plaintext API keys (plus URL-encoded variants) for exact scrubbing."""
        added = False
        with self._lock:
            for item in secrets:
                s = (item or "").strip()
                if len(s) < MIN_REGISTERED_SECRET_LEN or s.startswith("dpapi:v1:"):
                    continue
                if s not in self._exact:
                    self._exact.add(s)
                    added = True
                quoted = urllib.parse.quote(s, safe="")
                if len(quoted) >= MIN_REGISTERED_SECRET_LEN and quoted not in self._exact:
                    self._exact.add(quoted)
                    added = True
            if added:
                alts = sorted(self._exact, key=len, reverse=True)
                self._exact_rx = (
                    re.compile("|".join(re.escape(a) for a in alts)) if alts else None
                )

    def clear_for_tests(self) -> None:
        """Reset registered secrets (intended for isolated unit tests)."""
        with self._lock:
            self._exact.clear()
            self._exact_rx = None

    def scrub(self, text: str | None) -> str:
        """Scrub all exact registered secrets, known key prefixes, and auth headers/URLs."""
        if not text:
            return text or ""
        out = str(text)
        rx = self._exact_rx
        if rx is not None:
            out = rx.sub(lambda m: _mask_secret_token(m.group(0)), out)
        for pat in _KNOWN_KEY_PATTERNS:
            out = pat.sub(lambda m: _mask_secret_token(m.group(0)), out)
        for pat in _CONTEXT_PATTERNS:
            out = pat.sub(lambda m: m.group(1) + _mask_secret_token(m.group(2)), out)
        return out


_DEFAULT_SCRUBBER = SecretScrubber()


def get_secret_scrubber() -> SecretScrubber:
    """Return process-wide SecretScrubber singleton."""
    return _DEFAULT_SCRUBBER


def register_runtime_secrets(secrets: Iterable[str | None]) -> None:
    """Convenience helper registering keys into process-wide SecretScrubber."""
    _DEFAULT_SCRUBBER.register(secrets)


def scrub_secret_text(text: str | None) -> str:
    """Scrub secrets from arbitrary text BEFORE slicing/truncating or persisting to DB/logs."""
    return _DEFAULT_SCRUBBER.scrub(text)


class RedactingFormatter(logging.Formatter):
    """Logging Formatter wrapper that scrubs secrets from formatted text and tracebacks."""

    def __init__(self, inner: logging.Formatter | None = None) -> None:
        super().__init__()
        self._inner = inner or logging.Formatter()

    @property
    def inner_formatter(self) -> logging.Formatter:
        return self._inner

    def format(self, record: logging.LogRecord) -> str:
        rendered = self._inner.format(record)
        return scrub_secret_text(rendered)


def install_log_redaction(extra_loggers: Iterable[logging.Logger] = ()) -> None:
    """Ensure RedactingFormatter wraps every handler on root and application loggers."""
    targets: list[logging.Logger] = [logging.getLogger()]
    targets.extend(extra_loggers)
    seen: set[int] = set()
    for log_obj in targets:
        if id(log_obj) in seen:
            continue
        seen.add(id(log_obj))
        for handler in list(log_obj.handlers):
            cur_fmt = handler.formatter
            if not isinstance(cur_fmt, RedactingFormatter):
                handler.setFormatter(RedactingFormatter(cur_fmt))
