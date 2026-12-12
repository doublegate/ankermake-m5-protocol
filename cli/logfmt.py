import logging
import logging.handlers
import os
import threading

import click

import cli.redact
from cli.env import env_int

# Log files rotate by size (T-07.2-01, OPS-06): each file is renamed to <name>.1 at this many MB
# and this many old files are kept, so six log files on an SD card stay bounded.
_DEFAULT_LOG_MAX_MB = 10
_DEFAULT_LOG_BACKUPS = 4


class ColorFormatter(logging.Formatter):
    def __init__(self, fmt: str) -> None:
        super().__init__(fmt)

        self._colors = {
            logging.CRITICAL: "red",
            logging.ERROR: "red",
            logging.WARNING: "yellow",
            logging.INFO: "green",
            logging.DEBUG: "magenta",
        }

        self._marks = {
            logging.CRITICAL: "!",
            logging.ERROR: "E",
            logging.WARNING: "W",
            logging.INFO: "*",
            logging.DEBUG: "D",
        }

    def format(self, rec: logging.LogRecord) -> str:
        marks, colors = self._marks, self._colors
        return "".join(
            [
                click.style("[", fg="blue", bold=True),
                click.style(marks[rec.levelno], fg=colors[rec.levelno], bold=True),
                click.style("]", fg="blue", bold=True),
                " ",
                super().format(rec),
            ]
        )


class ExitOnExceptionHandler(logging.StreamHandler):
    def emit(self, record: logging.LogRecord) -> None:
        super().emit(record)
        # Exit the CLI on a critical error, but never inside a web request or service thread:
        # SystemExit is not an Exception, so it would silently kill that thread (SEC-17).
        if record.levelno == logging.CRITICAL and threading.current_thread() is threading.main_thread():
            raise SystemExit(127)


def log_rotation() -> tuple[int, int]:
    """(max bytes, backups) of a log file: ANKERCTL_LOG_MAX_MB (0: never rotate), ANKERCTL_LOG_BACKUPS."""
    max_mb = env_int("ANKERCTL_LOG_MAX_MB", _DEFAULT_LOG_MAX_MB, min_value=0) or 0
    backups = env_int("ANKERCTL_LOG_BACKUPS", _DEFAULT_LOG_BACKUPS, min_value=1) or _DEFAULT_LOG_BACKUPS
    return max_mb * 1024 * 1024, backups


class _SharedRotatingFileHandler(logging.handlers.RotatingFileHandler):
    """Size rotation that follows a rotation done by another process.

    Under gunicorn the handlers are set up before the fork, so the master and its worker each
    hold a descriptor for the same file. When one rotates, the other would keep writing to the
    renamed (and later deleted) file; like ``WatchedFileHandler``, this reopens the path when
    it no longer names the file being written.
    """

    def __init__(self, filename: str, maxBytes: int, backupCount: int) -> None:
        super().__init__(filename, maxBytes=maxBytes, backupCount=backupCount)
        self._identity = self._stream_identity()

    def _stream_identity(self) -> tuple[int, int] | None:
        if self.stream is None:
            return None
        try:
            st = os.fstat(self.stream.fileno())
        except (OSError, ValueError):
            return None
        return st.st_dev, st.st_ino

    def _reopen_if_rotated(self) -> None:
        try:
            st = os.stat(self.baseFilename)
            current: tuple[int, int] | None = (st.st_dev, st.st_ino)
        except FileNotFoundError:
            current = None
        if self.stream is not None and current == self._identity:
            return
        if self.stream is not None:
            self.stream.flush()
            self.stream.close()
        self.stream = self._open()
        self._identity = self._stream_identity()

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self._reopen_if_rotated()
        except OSError:
            self.handleError(record)
            return
        super().emit(record)

    def doRollover(self) -> None:
        super().doRollover()
        self._identity = self._stream_identity()


def _log_file_handler(path: str) -> logging.Handler:
    max_bytes, backups = log_rotation()
    return _SharedRotatingFileHandler(path, maxBytes=max_bytes, backupCount=backups)


def setup_logging(level: int = logging.INFO, log_dir: str | None = None) -> logging.Logger:
    handlers: list[logging.Handler] = [ExitOnExceptionHandler()]
    cli.redact.install()  # every record is redacted before any handler writes it (SEC-08)

    if log_dir:
        os.makedirs(log_dir, exist_ok=True)

        # Root logger file handler (everything)
        root_handler = _log_file_handler(os.path.join(log_dir, "ankerctl.log"))
        root_handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s"))
        handlers.append(root_handler)

        # Specific file handlers for named loggers
        loggers = {
            "mqtt": "mqtt.log",
            "web": "web.log",
            "history": "history.log",
            "timelapse": "timelapse.log",
            "homeassistant": "homeassistant.log",
        }

        for name, filename in loggers.items():
            logger = logging.getLogger(name)
            handler = _log_file_handler(os.path.join(log_dir, filename))
            handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s]: %(message)s"))
            logger.addHandler(handler)
            # We keep propagate=True so logs also go to root handler (stdout + ankerctl.log)

    logging.basicConfig(handlers=handlers, level=level)

    # Configure root logger formatter for stdout
    log = logging.getLogger()
    # basicConfig only adds handler if none exist, but we passed handlers explicitly.
    # The first handler in our list is ExitOnExceptionHandler (StreamHandler).
    # We need to set its formatter.
    for h in log.handlers:
        if isinstance(h, ExitOnExceptionHandler):
            h.setFormatter(ColorFormatter("%(message)s"))

    if log_dir:
        _emit_startup_messages(log_dir, loggers)

    return log


def _emit_startup_messages(log_dir, named_loggers):
    """Emit an INFO startup entry to each log file so they exist from the start.

    This ensures the Debug Tab's Log Viewer always has something to show
    immediately after the webserver starts, rather than waiting for the
    first real event to arrive.
    """
    startup_msg = "ankerctl webserver started - log initialized"

    # Root / ankerctl.log — use the root logger directly
    logging.getLogger().info(startup_msg)

    # Each named logger writes to its own file
    for name in named_loggers:
        logging.getLogger(name).info(startup_msg)
