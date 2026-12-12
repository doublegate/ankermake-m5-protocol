"""In-memory log buffers of the web app: the console log shown on the debug tab, the printer
alert buffer, and the filter that drops noisy access-log lines.
"""

import itertools
import logging
import threading
import time
from collections import deque
from typing import ClassVar

import cli.redact
from cli.env import env_int
from web import runtime


class _AccessLogNoiseFilter(logging.Filter):
    _IGNORED_SUBSTRINGS = (
        '"GET /static/',
        '"GET /favicon.ico',
        '"GET /api/console/logs',
        '"GET /api/printer/alerts',
        '"GET /api/printer/runtime-state',
        '"GET /api/camera/frame',
        '"GET /api/camera/stream',
        '"GET /api/filaments/service/swap',
    )

    def filter(self, record):
        message = record.getMessage()
        return not any(fragment in message for fragment in self._IGNORED_SUBSTRINGS)


def _configure_access_log_noise():
    werkzeug_log = logging.getLogger("werkzeug")
    if not any(isinstance(f, _AccessLogNoiseFilter) for f in werkzeug_log.filters):
        werkzeug_log.addFilter(_AccessLogNoiseFilter())


def _tail_after(entries, *, limit, after_id):
    """Select from a deque of entries with consecutive "id"s, oldest first: the last `limit`
    entries, or those after `after_id`. Returns (selected copies, first_id, last_id, truncated).

    The ids are consecutive, so "after after_id" is always a tail of known length: an idle poll
    (nothing new) touches no entry, and a busy one copies only what it returns (T-05.2-02).
    Call with the buffer's lock held.
    """
    first_id = entries[0]["id"] if entries else 0
    last_id = entries[-1]["id"] if entries else 0
    truncated = False
    if after_id is None:
        count = min(limit, len(entries))
    else:
        try:
            after_id = int(after_id)
        except (TypeError, ValueError):
            after_id = 0
        if entries and after_id < first_id - 1:
            truncated = True
        newer = max(0, last_id - max(after_id, first_id - 1)) if entries else 0
        count = min(newer, len(entries))
        if count > limit:
            truncated = True
            count = limit
    selected = [dict(entry) for entry in itertools.islice(reversed(entries), count)]
    selected.reverse()
    return selected, first_id, last_id, truncated


class _ConsoleLogBuffer:
    def __init__(self, max_lines=2000):
        self._entries = deque(maxlen=max_lines)
        self._next_id = 1
        self._lock = threading.Lock()

    @property
    def max_lines(self):
        return self._entries.maxlen or 0

    def append(self, text):
        text = str(text or "").rstrip("\r\n")
        if not text:
            return None
        with self._lock:
            entry = {"id": self._next_id, "text": text}
            self._entries.append(entry)
            self._next_id += 1
            return entry["id"]

    def snapshot(self, *, limit=200, after_id=None):
        limit = max(1, min(int(limit), self.max_lines or 1))
        with self._lock:
            selected, first_id, last_id, truncated = _tail_after(self._entries, limit=limit, after_id=after_id)

        return {
            "entries": selected,
            "first_id": first_id,
            "last_id": last_id,
            "next_after": last_id,
            "truncated": truncated,
            "max_lines": self.max_lines,
        }


class _ConsoleLogFormatter(logging.Formatter):
    _MARKS: ClassVar[dict[int, str]] = {
        logging.CRITICAL: "!",
        logging.ERROR: "E",
        logging.WARNING: "W",
        logging.INFO: "*",
        logging.DEBUG: "D",
    }

    def format(self, record):
        message = record.getMessage()
        if record.exc_info:
            # Reuse exc_text: cli.redact's record factory has already removed secrets from it.
            exc_text = record.exc_text or self.formatException(record.exc_info)
            message = f"{message}\n{exc_text}"
        if record.stack_info:
            message = f"{message}\n{self.formatStack(record.stack_info)}"
        message = cli.redact.redact(message)  # the console is shared; redact whatever got here
        mark = self._MARKS.get(record.levelno, "*")
        lines = str(message or "").splitlines() or [""]
        return "\n".join([f"[{mark}] {lines[0]}", *lines[1:]])


class _ConsoleLogBufferHandler(logging.Handler):
    def __init__(self, buffer):
        super().__init__(level=logging.DEBUG)
        self.buffer = buffer
        self._ankerctl_console_buffer_handler = True

    def emit(self, record):
        try:
            formatted = self.format(record)
            for line in str(formatted).splitlines():
                self.buffer.append(line)
        except Exception:
            self.handleError(record)


class _PrinterAlertBuffer:
    def __init__(self, max_entries=100):
        self._entries = deque(maxlen=max_entries)
        self._next_id = 1
        self._recent_keys = {}
        self._lock = threading.Lock()

    @property
    def max_entries(self):
        return self._entries.maxlen or 0

    def append(
        self,
        *,
        printer_index,
        printer_name,
        alert_type,
        title,
        message,
        level="warning",
        cooldown_sec=30,
    ):
        message = str(message or "").strip()
        if not message:
            return None

        title = str(title or "").strip() or message
        level = str(level or "warning").strip() or "warning"
        alert_key = f"{printer_index}:{alert_type}:{title}:{message}"
        now = time.monotonic()

        with self._lock:
            if cooldown_sec:
                last_seen = self._recent_keys.get(alert_key)
                if last_seen is not None and now - last_seen < float(cooldown_sec):
                    return None
            self._recent_keys[alert_key] = now
            stale_before = now - max(float(cooldown_sec or 0) * 4, 60.0)
            self._recent_keys = {key: seen_at for key, seen_at in self._recent_keys.items() if seen_at >= stale_before}

            entry = {
                "id": self._next_id,
                "created_at": time.time(),
                "printer_index": printer_index,
                "printer_name": printer_name,
                "type": alert_type,
                "title": title,
                "message": message,
                "level": level,
            }
            self._entries.append(entry)
            self._next_id += 1
            return entry["id"]

    def snapshot(self, *, limit=50, after_id=None):
        limit = max(1, min(int(limit), self.max_entries or 1))
        with self._lock:
            selected, first_id, last_id, truncated = _tail_after(self._entries, limit=limit, after_id=after_id)

        return {
            "entries": selected,
            "first_id": first_id,
            "last_id": last_id,
            "next_after": last_id,
            "truncated": truncated,
            "max_entries": self.max_entries,
        }


def _get_console_log_buffer():
    buffer = getattr(runtime.app, "console_log_buffer", None)
    if buffer is None:
        max_lines = env_int("ANKERCTL_CONSOLE_BUFFER_LINES", 2000, min_value=100)
        buffer = _ConsoleLogBuffer(max_lines=max_lines)
        runtime.app.console_log_buffer = buffer

    root = logging.getLogger()
    for handler in root.handlers:
        if getattr(handler, "_ankerctl_console_buffer_handler", False):
            if getattr(handler, "buffer", None) is not buffer:
                buffer = handler.buffer
                runtime.app.console_log_buffer = buffer
            return buffer

    if not root.handlers:
        return buffer

    handler = _ConsoleLogBufferHandler(buffer)
    handler.setFormatter(_ConsoleLogFormatter())
    root.addHandler(handler)
    return buffer


def _get_printer_alert_buffer():
    buffer = getattr(runtime.app, "printer_alert_buffer", None)
    if buffer is None:
        max_entries = env_int("ANKERCTL_PRINTER_ALERT_BUFFER_SIZE", 100, min_value=10)
        buffer = _PrinterAlertBuffer(max_entries=max_entries)
        runtime.app.printer_alert_buffer = buffer
    return buffer


def _record_printer_alert(
    *,
    printer_index,
    printer_name,
    alert_type,
    title,
    message,
    level="warning",
    cooldown_sec=30,
):
    buffer = _get_printer_alert_buffer()
    return buffer.append(
        printer_index=printer_index,
        printer_name=printer_name,
        alert_type=alert_type,
        title=title,
        message=message,
        level=level,
        cooldown_sec=cooldown_sec,
    )
