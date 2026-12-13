"""Keep secrets out of log records (SEC-08, OPS-04).

``install()`` wraps the logging record factory so every record, from every logger (including
Werkzeug's access log, which logs request lines such as ``GET /?apikey=...``), has its
formatted message redacted before any handler (stream, file, console buffer) sees it:

- ``apikey=<value>`` query parameters,
- ``X-Api-Key: <value>`` headers and ``api_key=<value>`` pairs,
- ``X-Ankerctl-Internal-Video: <token>`` headers (internal ffmpeg readers),
- ``Authorization: Bearer <key>``, ``?token=`` (webcam tokens) and the app-key flow's tokens in
  ``/plugin/appkeys/{request,auth,decision}/<token>`` paths,
- and the literal values registered with ``set_secrets()`` wherever they appear.
"""

import logging
import re
import threading
from collections.abc import Iterable

_REPLACEMENT = "REDACTED"
_PATTERNS = (
    re.compile(r"(?i)([?&]camera_token=)[^&\s\"'#]+"),
    re.compile(r"(?i)([?&]apikey=)[^&\s\"'#]+"),
    re.compile(r"(?i)(x-api-key:\s*)[^\s\"',;]+"),
    # The internal /video token in ffmpeg's -headers (T-02.9-02): per-reader values, so a
    # pattern rather than set_secrets().
    re.compile(r"(?i)(x-ankerctl-internal-video:\s*)[^\s\"',;]+"),
    re.compile(r"(?i)(\bapi_key\s*[=:]\s*)[^\s\"',;&]+"),
    # OctoPrint-compatible layer (ADR 0014): Bearer keys, the per-key webcam token and the
    # app-key flow's tokens, which travel in the URL path of the poll, dialog and decision.
    re.compile(r"(?i)(authorization:\s*bearer\s+)[^\s\"',;]+"),
    re.compile(r"(?i)([?&]token=)[^&\s\"']+"),
    re.compile(r"(/plugin/appkeys/(?:request|auth|decision)/)[^/?\s\"']+"),
)

_lock = threading.Lock()
_secrets: tuple[str, ...] = ()
_installed = False


def set_secrets(values: Iterable[object] | None) -> None:
    """Register literal secret values to redact (empty and very short values are ignored)."""
    global _secrets
    cleaned = {str(v) for v in values or () if v and len(str(v)) >= 6}
    with _lock:
        # Longest first, so a secret containing another is replaced whole.
        _secrets = tuple(sorted(cleaned, key=len, reverse=True))


def redact(text: str) -> str:
    """Return ``text`` with registered secrets and key-bearing patterns replaced."""
    for secret in _secrets:
        if secret in text:
            text = text.replace(secret, _REPLACEMENT)
    for pattern in _PATTERNS:
        text = pattern.sub(lambda m: m.group(1) + _REPLACEMENT, text)
    return text


def install() -> None:
    """Redact every log record at creation (idempotent)."""
    global _installed
    with _lock:
        if _installed:
            return
        previous = logging.getLogRecordFactory()

        def factory(*args, **kwargs):
            record = previous(*args, **kwargs)
            try:
                message = record.getMessage()
            except Exception:
                return record  # leave malformed records to logging's own error handling
            cleaned = redact(message)
            if cleaned != message:
                record.msg, record.args = cleaned, ()
            if record.exc_info:
                # Format the traceback now so the secret can be removed from it too; Formatter
                # reuses exc_text instead of formatting exc_info again.
                record.exc_text = redact(logging.Formatter().formatException(record.exc_info))
            return record

        logging.setLogRecordFactory(factory)
        _installed = True
