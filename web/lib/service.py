import atexit
import contextlib
import logging
import math
import queue
import time
from collections.abc import Callable, Iterator
from enum import Enum
from queue import Queue
from threading import Event, Lock, RLock, Thread, current_thread
from typing import Any, Self

log = logging.getLogger(__name__)

_SERVICE_MIN_ITERATION_SEC = 0.010
_START_FAILURE_REPEAT_NOTICE_SECONDS = 10.0
_START_FAILURE_REPEAT_NOTICE_COUNT = 5
_REPLACE_SERVICE_STOP_TIMEOUT_SECONDS = 5.0
_REPLACE_SERVICE_JOIN_TIMEOUT_SECONDS = 1.0
# Upper bound for stopping every service on SIGTERM/SIGINT or at exit (OPS-03). Below the web
# server's graceful timeout (web/server.py) and the systemd unit's TimeoutStopSec, so a stuck
# service is reported instead of the process being killed in the middle of the shutdown.
SHUTDOWN_TIMEOUT_SECONDS = 10.0
# How often a quiet stream() checks whether its consumer is still there.
_STREAM_POLL_SEC = 1.0


class Holdoff:
    """Retry delay on the monotonic clock (immune to NTP/DST wall-clock steps)."""

    def __init__(self) -> None:
        self.deadline: float | None = None

    # Monotonic seconds: an NTP step of the wall clock must not stretch or
    # skip a retry holdoff.
    def reset(self, delay: float | None = None) -> None:
        self.deadline = time.monotonic()
        if delay:
            self.deadline += delay

    @property
    def passed(self) -> bool:
        return self.deadline is None or time.monotonic() > self.deadline


# Consecutive start failures retry after 1, 2, 4, 8 and then at most 15 seconds, so an
# unreachable broker or printer is not hammered every second; a successful start resets it.
_START_RETRY_BASE_SEC = 1
_START_RETRY_MAX_SEC = 15


class ServiceError(Exception):
    pass


class ServiceStoppedError(ServiceError):
    pass


class ServiceUnavailableError(ServiceError):
    """The service did not become ready within the caller's deadline (it keeps retrying).

    ``retry_after`` (seconds) is set when the service is in a known back-off that outlasts the
    deadline: the answer is immediate and expected, not a timeout.
    """

    def __init__(self, msg: str = "", retry_after: float | None = None) -> None:
        super().__init__(msg)
        self.retry_after = retry_after


class ServiceSignal(Exception):
    pass


class ServiceRestartSignal(ServiceSignal):
    def __init__(self, msg: str = "", delay: float = 1.0) -> None:
        super().__init__(msg)
        self.delay = delay


class RunState(Enum):
    Starting = 2
    Running = 3
    # Idle     = 4
    Stopping = 5
    Stopped = 6


class Service(Thread):
    def __init__(self) -> None:
        super().__init__()
        self.running = True
        self.persistent = False
        self.deadline = None
        self.state = RunState.Stopped
        self.wanted = False
        self._event = Event()
        self.handlers: list[Callable[[Any], object]] = []
        self._holdoff = Holdoff()
        # A ServiceRestartSignal's delay, spent between the stop and the next start.
        self._restart_delay = 0.0
        # Set from a ServiceRestartSignal until the worker starts again: worker_stop() may have
        # kept something for that restart, which worker_abandon() releases if it never comes.
        self._restart_pending = False
        self._start_failure_signature = None
        self._start_failure_count = 0
        self._start_failure_last_notice_at = 0.0
        self._start_failure_suppressed = False
        # N-5: Event-based ready/stopped signalling — no polling loops
        self._ready_event = Event()
        self._stopped_event = Event()
        self._stopped_event.set()  # starts in stopped state
        # Serialize overlapping restart() calls: a stale `wanted` snapshot taken
        # before another thread's stop()/start() sequence can otherwise leave
        # the service stopped after two concurrent restarts.
        self._restart_lock = Lock()
        # S-4: snapshot-based handler dispatch to avoid holding lock during callbacks
        self._handlers_lock = Lock()
        self._handlers_snapshot: tuple[Callable[[Any], object], ...] = ()
        self._handlers_dirty = False
        self.daemon = True
        super().start()

    @property
    def name(self) -> str:  # type: ignore[override]  # read-only here; Thread.name is writable
        return type(self).__name__

    # Decide on `wanted` alone: the thread may not have acted on the previous
    # request yet, so `state` can still show the old value. Checking it here
    # dropped a stop() issued right after start() (and vice versa).
    def start(self) -> None:
        if self.wanted:
            return
        log.info(f"{self.name}: Requesting start")
        self.wanted = True
        self._event.set()

    def stop(self) -> None:
        if not self.wanted:
            return
        log.info(f"{self.name}: Requesting stop")
        self.wanted = False
        self._restart_delay = 0.0  # a later deliberate start must not inherit a back-off
        self._event.set()

    def wake(self) -> None:
        """Cancel the current holdoff and wake the service thread immediately.

        Safe to call from any thread. Used when an external event means the
        service should stop waiting (e.g. a new WebSocket client connected).
        """
        self._holdoff.reset()
        self._restart_delay = 0.0
        self._event.set()

    def restart(self) -> None:
        with self._restart_lock:
            log.info(f"{self.name}: Requesting restart")
            wanted = self.wanted
            self.stop()
            self.await_stopped()
            if wanted:
                self.start()
                self.await_ready()

    def shutdown(self, timeout: float | None = None) -> None:
        """Stop the worker and end the thread. With ``timeout`` (seconds) the wait is bounded:
        a worker still stopping then is left to finish on its own (the thread is a daemon)."""
        deadline = None if timeout is None else time.monotonic() + max(0.0, float(timeout))

        def remaining() -> float | None:
            return None if deadline is None else max(0.0, deadline - time.monotonic())

        if self.state != RunState.Stopped:
            self.stop()
            self.await_stopped(timeout=remaining())

        self.running = False
        self._event.set()
        return self.join(remaining())

    def idle(self, timeout: float | None = None) -> None:
        if self._event.wait(timeout=timeout):
            self._event.clear()

    def _reset_start_failure_tracking(self):
        self._start_failure_signature = None
        self._start_failure_count = 0
        self._start_failure_last_notice_at = 0.0
        self._start_failure_suppressed = False
        self._start_retry_count = 0

    def _start_retry_delay(self, exc):
        explicit = getattr(exc, "delay", None)
        if explicit is not None:
            return explicit
        self._start_retry_count = getattr(self, "_start_retry_count", 0) + 1
        return min(_START_RETRY_MAX_SEC, _START_RETRY_BASE_SEC * 2 ** (self._start_retry_count - 1))

    def _log_start_failure(self, exc, *, retrying, delay=1):
        if isinstance(exc, TimeoutError):
            return
        if (not retrying) and isinstance(exc, ServiceStoppedError):
            return

        signature = (type(exc), str(exc), bool(retrying))
        now = time.monotonic()
        unit = "second" if delay == 1 else "seconds"
        action = f"Retrying in {delay:g} {unit}." if retrying else "Shutting down service."

        if signature != self._start_failure_signature:
            self._start_failure_signature = signature
            self._start_failure_count = 1
            self._start_failure_last_notice_at = now
            self._start_failure_suppressed = False
            if retrying and not isinstance(exc, ServiceStoppedError):
                log.exception(f"{self.name}: Failed to start worker: {exc}. {action}")  # noqa: LOG004 -- only called from the except block in worker start, so exc is the active exception
            else:
                log.error(f"{self.name}: Failed to start worker: {exc}. {action}")
            return

        self._start_failure_count += 1
        count = self._start_failure_count

        if not self._start_failure_suppressed:
            self._start_failure_suppressed = True
            self._start_failure_last_notice_at = now
            log.warning(
                "%s: Start failure is repeating (%s). Suppressing duplicate start-failure logs while %s",
                self.name,
                exc,
                "retrying" if retrying else "stopping",
            )
            return

        if (now - self._start_failure_last_notice_at) < _START_FAILURE_REPEAT_NOTICE_SECONDS and (
            count % _START_FAILURE_REPEAT_NOTICE_COUNT
        ) != 0:
            return

        self._start_failure_last_notice_at = now
        log.warning(
            "%s: Failed to start worker: %s. %s (seen %s times)",
            self.name,
            exc,
            action,
            count,
        )

    def _attempt_start(self):
        try:
            log.debug(f"{self.name} worker starting..")
            self.worker_start()
        except Exception as E:
            if self.wanted:
                delay = self._start_retry_delay(E)
                self._log_start_failure(E, retrying=True, delay=delay)
                self._holdoff.reset(delay=delay)
            else:
                self._log_start_failure(E, retrying=False)
                self._abandon_worker()  # before await_stopped() can return
                self.state = RunState.Stopped
                self._stopped_event.set()
        else:
            self._reset_start_failure_tracking()
            log.info(f"{self.name}: Worker started")
            self.state = RunState.Running
            self._restart_pending = False
            self._ready_event.set()
            self._stopped_event.clear()

    def _attempt_run(self):
        _t0 = time.monotonic()
        try:
            self.worker_run(timeout=0.1)
        except ServiceRestartSignal as sig:
            log.info(f"{self.name}: Service requested restart.")
            # Disconnect now and spend the delay before the next start, disconnected: the
            # delay used to be spent before the stop, still on the dead connection, and the
            # start then followed at once. Not ready from here until the worker starts again.
            self._restart_delay = max(0.0, float(getattr(sig, "delay", 1.0) or 0.0))
            self._restart_pending = True
            self._ready_event.clear()
            self._holdoff.reset()
            self.state = RunState.Stopping
            return
        except Exception:
            log.exception(f"{self.name}: Unexpected exception while running worker")
            log.warning(f"{self.name}: Stopping worker due to exception")
            self._holdoff.reset()
            self.state = RunState.Stopping
            return
        _elapsed = time.monotonic() - _t0
        _floor = getattr(self, "_min_iteration_sec", _SERVICE_MIN_ITERATION_SEC)
        _remaining = _floor - _elapsed
        if _remaining > 0:
            time.sleep(_remaining)

    def _attempt_stop(self):
        try:
            self.worker_stop()
        except Exception as E:
            log.exception(f"{self.name}: Failed to stop worker: {E}. Retrying in 1 second.")
            self._holdoff.reset(delay=1)
        else:
            log.info(f"{self.name}: Worker stopped")
            self._ready_event.clear()
            if self._restart_pending and self.wanted:
                # Restarting itself: straight to Starting, never Stopped, because
                # await_stopped() returns on the Stopped state as well as the event. A stop()
                # from here on is handled in Starting, which cleans up before Stopped.
                delay, self._restart_delay = self._restart_delay, 0.0
                self._holdoff.reset(delay=delay or None)
                self.state = RunState.Starting
                return
            # Stopped for good: release what a pending restart kept before the service reads
            # as stopped (replace_service and restart_all wait on it).
            self._abandon_worker()
            self.state = RunState.Stopped
            self._stopped_event.set()

    def run(self) -> None:
        self.worker_init()

        while self.running:
            if self.state == RunState.Starting:
                if not self.wanted:
                    # stop() called during retry holdoff — don't wait, go directly to Stopped.
                    # The worker may have kept something across its own restart.
                    self._abandon_worker()
                    self.state = RunState.Stopped
                    self._ready_event.clear()
                    self._stopped_event.set()
                elif self._holdoff.passed:
                    self._attempt_start()
                else:
                    self.idle(timeout=0.1)

            elif self.state == RunState.Running:
                if self.wanted:
                    self._attempt_run()
                else:
                    log.debug(f"{self.name}: Stopping worker")
                    self._holdoff.reset()
                    self.state = RunState.Stopping

            elif self.state == RunState.Stopping:
                if self._holdoff.passed:
                    self._attempt_stop()
                else:
                    self.idle(timeout=0.1)

            elif self.state == RunState.Stopped:
                if self.wanted:
                    log.debug(f"{self.name}: Starting worker")
                    delay, self._restart_delay = self._restart_delay, 0.0
                    self._holdoff.reset(delay=delay or None)
                    self.state = RunState.Starting
                    self._stopped_event.clear()  # service is no longer stopped once it starts trying
                else:
                    # Nothing to do until start(), wake() or shutdown(), which all set the
                    # event: no timer (T-05.4-01; was ten wake-ups a second per stopped service).
                    self.idle(timeout=None)
            else:
                raise ValueError("Unknown state value")

        log.debug(f"{self.name}: Shutting down thread")
        # Stopping means worker_start() succeeded but worker_stop() has not
        # run yet (e.g. shutdown during a restart holdoff).
        if self.state in (RunState.Running, RunState.Stopping):
            self.handlers.clear()
            with self._handlers_lock:
                self._handlers_snapshot = ()
                self._handlers_dirty = False
            self.worker_stop()
        else:
            self._abandon_worker()  # Starting or Stopped: only acts on a pending restart
        log.debug(f"{self.name}: Thread exit")

    def _abandon_worker(self):
        if not self._restart_pending:
            return
        self._restart_pending = False
        try:
            self.worker_abandon()
        except Exception:
            log.exception(f"{self.name}: worker_abandon() failed")

    def worker_init(self) -> None:
        pass

    def worker_abandon(self) -> None:
        """A start that was pending (a restart's delay, or a retry) is cancelled: release
        anything worker_stop() kept for the restart. worker_start() has not run again."""

    def worker_start(self) -> None:
        pass

    def worker_run(self, timeout: float) -> None:
        pass

    def worker_stop(self) -> None:
        pass

    def notify(self, data: Any) -> None:
        # S-4: Use a snapshot of handlers to avoid holding a lock during callbacks.
        # Rebuild the snapshot only when the handler list has changed.
        if self._handlers_dirty:
            with self._handlers_lock:
                self._handlers_snapshot = tuple(self.handlers)
                self._handlers_dirty = False
        for handler in self._handlers_snapshot:
            try:
                handler(data)
            except Exception:
                log.exception("handler error")

    @contextlib.contextmanager
    def tap(self, handler: Callable[[Any], object]) -> Iterator[Self]:
        with self._handlers_lock:
            self.handlers.append(handler)
            self._handlers_dirty = True
        try:
            yield self
        finally:
            with self._handlers_lock:
                try:
                    self.handlers.remove(handler)
                except ValueError:
                    pass
                else:
                    self._handlers_dirty = True

    def backoff_remaining(self) -> float:
        """Seconds until a pending (re)start may run: a restart's delay or a failed start's
        retry. 0 when none is pending."""
        deadline = self._holdoff.deadline
        if self.state != RunState.Starting or not self.wanted or deadline is None:
            return 0.0
        return max(0.0, deadline - time.monotonic())

    def await_ready(self, timeout: float | None = None) -> bool:
        """Block until the worker started. With ``timeout`` (seconds), raise
        ServiceUnavailableError instead of waiting longer: a request must not hang while a
        service keeps failing to start (issue #133). Without it, wait as long as it takes."""
        deadline = None if timeout is None else time.monotonic() + max(0.0, float(timeout))
        # N-5: Use Event.wait instead of polling loop
        while True:
            log.debug(f"{self.name}: Awaiting ready ({self.state})")
            if not (self.running and self.wanted):
                raise ServiceStoppedError(f"{self.name}: Waiting for stopped thread")
            if deadline is not None and time.monotonic() >= deadline:
                raise ServiceUnavailableError(f"{self.name}: not ready after {timeout:g} s")
            if deadline is not None:
                backoff = self.backoff_remaining()
                if backoff > 0 and backoff >= deadline - time.monotonic():
                    # Cannot be ready before the deadline: answer now instead of waiting it out.
                    raise ServiceUnavailableError(
                        f"{self.name}: reconnecting in {math.ceil(backoff)} s", retry_after=backoff
                    )

            if self._ready_event.wait(timeout=0.4):
                log.debug(f"{self.name}: Ready")
                return True

            if self.state == RunState.Running:
                log.debug(f"{self.name}: Ready (state check)")
                return True

    def await_stopped(self, timeout: float | None = None) -> bool:
        deadline = None
        if timeout is not None:
            deadline = time.monotonic() + max(0.0, float(timeout))

        while True:
            if self.wanted:
                log.warning(f"{self.name}: Service started while waiting for it to stop")
                return False

            # N-5: Use Event.wait for stopped state
            wait_timeout = 0.4
            if deadline is not None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    log.warning(f"{self.name}: Timed out waiting for service to stop")
                    return False
                wait_timeout = min(wait_timeout, remaining)

            if self._stopped_event.wait(timeout=wait_timeout):
                log.debug(f"{self.name}: Stopped")
                return True

            if self.state == RunState.Stopped:
                log.debug(f"{self.name}: Stopped (state check)")
                return True


class ServiceManager:
    def __init__(self) -> None:
        self.svcs: dict[str, Service] = {}
        self.refs: dict[str, int] = {}
        self.shutting_down = False
        # S-3: RLock for nested borrow() calls (e.g. a service borrowing another)
        self._lock = RLock()
        # atexit() runs once: on SIGTERM/SIGINT (web/server.py) and again at interpreter exit.
        self._shutdown_lock = Lock()
        self._shutdown_done = Event()
        atexit.register(self.atexit)

    def __iter__(self):
        return iter(self.svcs)

    def __contains__(self, name):
        return name in self.svcs

    def atexit(self, timeout: float | None = SHUTDOWN_TIMEOUT_SECONDS) -> None:
        """Stop every service, PPPP last (OPS-03).

        Called on SIGTERM/SIGINT by the web server and registered with ``atexit``. It runs once:
        a later call waits for the first one to finish (at most ``timeout``) and returns. The whole
        shutdown is bounded by ``timeout`` seconds (None: no bound); a service that has not stopped
        by then is logged and left to the process exit, as its thread is a daemon.
        """
        with self._shutdown_lock:
            first = not self.shutting_down
            self.shutting_down = True
        if not first:
            self._shutdown_done.wait(timeout)
            return
        try:
            self._shutdown(timeout)
        finally:
            self._shutdown_done.set()

    def _shutdown(self, timeout: float | None) -> None:
        deadline = None if timeout is None else time.monotonic() + max(0.0, float(timeout))

        def remaining() -> float | None:
            return None if deadline is None else max(0.0, deadline - time.monotonic())

        log.debug("ServiceManager: Shutting down threads..")
        self.dump()

        stop_order = [
            *(name for name in self.svcs if name == "videoqueue" or name.startswith("videoqueue:")),
            "filetransfer",
            *(name for name in self.svcs if name.startswith("mqttqueue")),
            *(name for name in self.svcs if name == "pppp" or name.startswith("pppp:")),
        ]
        seen = set()
        ordered_names = []
        for name in stop_order:
            if name in self.svcs and name not in seen:
                ordered_names.append(name)
                seen.add(name)
        for name in self.svcs:
            if name not in seen:
                ordered_names.append(name)
                seen.add(name)

        for name in ordered_names:
            svc = self.svcs[name]
            if svc.state != RunState.Stopped:
                svc.stop()

        log.debug("ServiceManager: Waiting for threads to stop..")
        self.dump()
        for name in ordered_names:
            self.svcs[name].await_stopped(timeout=remaining())

        log.debug("ServiceManager: Cleaning up threads..")
        self.dump()
        for name in ordered_names:
            self.svcs[name].shutdown(timeout=remaining())

        lingering = [name for name in ordered_names if getattr(self.svcs[name], "is_alive", lambda: False)()]
        if lingering:
            log.warning(
                f"ServiceManager: Shutdown timed out after {timeout:g} s; still stopping: {', '.join(lingering)}"
            )
        else:
            log.info("ServiceManager: Shutdown complete")

    def dump(self) -> None:
        log.debug("Service state")
        for name in self.svcs:
            svc = self.svcs[name]
            ref = self.refs[name]
            log.debug(f"  [{ref:>4}] {name:20} running={svc.running} state={svc.state} wanted={svc.wanted}")

    def register(self, name: str, svc: Service) -> None:
        if name in self:
            raise KeyError(f"Trying to register {name!r} as {svc} while already taken by {self.svcs[name]}")

        self.svcs[name] = svc
        self.refs[name] = 0

    def unregister(self, name: str) -> None:
        if name not in self:
            raise KeyError(f"Trying to unregister unknown service {name!r}")

        if self.refs[name]:
            raise ServiceError(f"Trying to unregister service {name!r} with {self.refs[name]} reference(s)")

        del self.svcs[name]
        del self.refs[name]

    @staticmethod
    def _wake_for_replacement(name, old):
        """Set the old service's wake-up event so its loop notices it should stop."""
        try:
            if hasattr(old, "_event"):
                old._event.set()
        except Exception as exc:
            log.debug("%s: waking the old service failed: %s", name, exc)

    def replace_service(self, name: str, svc: Service) -> None:
        if name not in self:
            raise KeyError(f"Trying to replace unknown service {name!r}")

        old = self.svcs[name]
        stopped = old.state == RunState.Stopped
        replacing_current_thread = old is current_thread()
        try:
            old.stop()
        except Exception as exc:
            log.debug("%s: stop() of the old service failed: %s", name, exc)
        with contextlib.suppress(AttributeError):
            old.wanted = False
        self._wake_for_replacement(name, old)
        try:
            if hasattr(old, "_force_close_api"):
                old._force_close_api()
        except Exception as exc:
            log.debug("%s: closing the old service's connection failed: %s", name, exc)

        if not stopped and replacing_current_thread:
            log.warning("%s: Replacement requested from the old service thread; skipping stop wait", name)
        elif not stopped:
            try:
                stopped = old.await_stopped(timeout=_REPLACE_SERVICE_STOP_TIMEOUT_SECONDS)
            except Exception as exc:
                stopped = False
                log.warning("%s: Failed waiting for old service %r to stop before replacement: %s", name, old, exc)

        if not stopped:
            log.warning(
                "%s: Replacing service before old worker fully stopped after %.1fs",
                name,
                _REPLACE_SERVICE_STOP_TIMEOUT_SECONDS,
            )

        with contextlib.suppress(AttributeError):
            old.running = False
        self._wake_for_replacement(name, old)
        try:
            if hasattr(old, "join") and not replacing_current_thread:
                old.join(timeout=_REPLACE_SERVICE_JOIN_TIMEOUT_SECONDS)
        except RuntimeError:
            pass

        with self._lock:
            self.svcs[name] = svc
            self.refs[name] = 0

    def restart_all(self, await_ready: bool = True, before_start: Callable[[], object] | None = None) -> None:
        """Stop every service, then start the wanted ones again.

        ``before_start`` runs once while all workers are stopped (used to re-open databases a
        backup restore replaced).
        """
        wanted = {}

        for name, svc in self.svcs.items():
            wanted[name] = svc.wanted
            svc.stop()

        for svc in self.svcs.values():
            svc.await_stopped()

        if before_start is not None:
            before_start()

        for name, svc in self.svcs.items():
            if not wanted[name]:
                continue

            svc.start()

            if not await_ready:
                continue

            # ignore service stopped error, since restart_all() is a
            # best-effort function.
            with contextlib.suppress(ServiceStoppedError):
                svc.await_ready()

    def get(self, name: str, ready: bool = True, timeout: float | None = None) -> Service:
        if name not in self:
            raise KeyError(f"Requested unknown service {name!r}")

        # S-3: Acquire lock to safely increment ref and decide whether to start.
        # await_ready() must be called OUTSIDE the lock to avoid deadlocks when
        # a service calls borrow() on another service during its own startup.
        with self._lock:
            svc = self.svcs[name]
            self.refs[name] += 1

            # Never request a fresh start while the old worker is still stopping.
            # Let it finish that transition first, then start cleanly. A stop the service
            # asked for itself (a restart: still wanted) needs no wait; await_ready below
            # waits for the worker to come back.
            stopping = svc.state == RunState.Stopping and not svc.wanted

        if stopping:
            svc.await_stopped()

        with self._lock:
            svc = self.svcs[name]
            should_start = False
            if (
                self.refs[name] == 1
                or (not svc.wanted and svc.state == RunState.Stopped)
                or svc.state == RunState.Stopped
            ):
                should_start = True

            if should_start:
                svc.start()

        try:
            if ready:
                # OUTSIDE the lock; the deadline is passed only when given, so services
                # with a plain await_ready() keep working.
                svc.await_ready() if timeout is None else svc.await_ready(timeout=timeout)

            return svc

        except ServiceError:
            self.put(name, svc)
            raise

    def put(self, name: str, svc: Service | None = None) -> None:
        """Release a reference taken by get().

        Pass the instance get() returned when available: after
        replace_service() the reference belongs to the old instance, and
        releasing it must not decrement (or stop) the replacement.
        """
        if name not in self:
            raise KeyError(f"Requested unknown service {name!r}")

        with self._lock:
            current = self.svcs[name]
            if svc is not None and svc is not current:
                log.debug(f"ServiceManager: ignoring release of replaced {name!r}")
                return
            svc = current

            if not self.refs[name]:
                log.warning(f"ServiceManager: unbalanced release of {name!r}")
                return

            self.refs[name] -= 1

            if not self.refs[name]:
                if getattr(svc, "persistent", False):
                    return
                svc.stop()

    @contextlib.contextmanager
    def borrow(self, name: str, timeout: float | None = None) -> Iterator[Service]:
        """Borrow a ready service. ``timeout`` bounds the wait for readiness (see get())."""
        svc = self.get(name) if timeout is None else self.get(name, timeout=timeout)
        try:
            yield svc
        finally:
            self.put(name, svc)

    @staticmethod
    def _enqueue_stream_item(q, data):
        if q.maxsize and q.full():
            with contextlib.suppress(queue.Empty):
                q.get_nowait()
        # If another producer won the race, drop the stale realtime item.
        with contextlib.suppress(queue.Full):
            q.put_nowait(data)

    def stream(self, name: str, maxsize: int = 0, keep_streaming: Callable[[], bool] | None = None) -> Iterator[Any]:
        """Yield service notifications while the service runs.

        keep_streaming, if given, is polled while no data arrives; returning
        False ends the stream. Without it a consumer that went away during a
        quiet period (e.g. a closed WebSocket) is only noticed on the next
        send, keeping the borrow and the handler thread alive meanwhile.
        """
        try:
            with self.borrow(name) as svc:
                q: Queue[Any] = Queue(maxsize=max(0, int(maxsize or 0)))

                with svc.tap(lambda data: self._enqueue_stream_item(q, data)):
                    # Through the service's own restarts (still wanted), so a consumer such as
                    # the page's /ws/mqtt socket is not dropped and reconnected each time.
                    while svc.state == RunState.Running or (svc.wanted and svc.running):
                        try:
                            data = q.get(timeout=_STREAM_POLL_SEC)
                        except queue.Empty:
                            if keep_streaming is not None and not keep_streaming():
                                return
                            continue
                        yield data
        except (EOFError, OSError, ServiceStoppedError):
            return
