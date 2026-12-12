"""
Test suite for service crash recovery and resilience
Tests service restart, state preservation, error handling

The tests wait for the service threads with events instead of fixed sleeps (QUAL-11). Twelve
placeholder tests whose bodies were only comments and ``pass`` (one also patched a class and
asserted nothing) were removed; the behaviour they named is tested elsewhere:

- MQTT reconnect after a broker drop: test_mqtt_disconnect.py; pending print starts and print
  state across restarts: test_mqttqueue_service.py and test_restart_holdoff.py.
- failed uploads: test_upload_failure_memory.py and test_service_recovery_paths.py.
- timelapse resume and assembly: test_timelapse_service.py and test_timelapse_encoding.py.
- shutdown and restart ordering: test_service_framework.py and test_restart_holdoff.py.
"""

import threading
import time
from types import SimpleNamespace

from web.lib.service import RunState, Service, ServiceManager, ServiceRestartSignal

WAIT = 5.0


class MockCrashingService(Service):
    """Test service that can be forced to crash; its hooks set events when they run."""

    def __init__(self, crash_on_run=False, crash_on_start=False):
        self.crash_on_run = crash_on_run
        self.crash_on_start = crash_on_start
        self.init_called = False
        self.start_called = 0
        self.run_called = 0
        self.stop_called = 0
        self.started = threading.Event()
        self.ran = threading.Event()
        super().__init__()

    def worker_init(self):
        self.init_called = True

    def worker_start(self):
        self.start_called += 1
        self.started.set()
        if self.crash_on_start:
            raise RuntimeError("Simulated crash in worker_start")

    def worker_run(self, timeout):
        self.run_called += 1
        self.ran.set()
        if self.crash_on_run:
            raise RuntimeError("Simulated crash in worker_run")
        time.sleep(0.01)  # one unit of simulated work

    def worker_stop(self):
        self.stop_called += 1


def _shutdown_service(service):
    service.stop()
    service.await_stopped()
    service.shutdown()


class TestServiceCrashRecovery:
    """Test service recovery after crashes"""

    def test_service_restart_signal_triggers_restart(self):
        """ServiceRestartSignal in worker_run triggers clean restart"""

        class RestartingService(Service):
            def __init__(self):
                self.restart_count = 0
                self.restarted = threading.Event()
                super().__init__()

            def worker_run(self, timeout):
                self.restart_count += 1
                if self.restart_count == 1:
                    raise ServiceRestartSignal("Intentional restart", delay=0)
                self.restarted.set()
                time.sleep(0.01)

        service = RestartingService()
        manager = ServiceManager()
        manager.register("test", service)

        with manager.borrow("test") as svc:
            assert svc.restarted.wait(WAIT)

        assert svc.restart_count >= 2
        service.await_stopped()
        service.shutdown()

    def test_worker_run_exception_retries_service(self):
        """Unhandled exception in worker_run keeps the service retrying."""
        service = MockCrashingService(crash_on_run=True)
        try:
            service.start()
            assert service.ran.wait(WAIT)
            service.ran.clear()
            assert service.ran.wait(WAIT), "the service did not run again after the crash"
            assert service.start_called >= 2
            assert service.wanted is True
        finally:
            _shutdown_service(service)

    def test_worker_start_exception_retries_until_service_is_stopped(self):
        """Exception in worker_start is retried until the service is stopped."""
        service = MockCrashingService(crash_on_start=True)
        try:
            service.start()
            assert service.started.wait(WAIT)
            assert service.state == RunState.Starting
            assert not service.ran.is_set()
        finally:
            _shutdown_service(service)
        assert service.state == RunState.Stopped

    def test_service_manager_ref_counting_after_crash(self):
        """ServiceManager ref counting works after service crash"""
        manager = ServiceManager()
        service = MockCrashingService()
        manager.register("crash_test", service)

        # Borrow and release
        _ = manager.get("crash_test")
        assert manager.refs["crash_test"] == 1

        manager.put("crash_test")
        assert manager.refs["crash_test"] == 0

        # Service should have stopped
        service.await_stopped()
        assert service.state == RunState.Stopped
        service.shutdown()


class TestConcurrentServiceRestarts:
    """Test multiple services restarting simultaneously"""

    def test_multiple_service_restarts_dont_deadlock(self):
        """Two running services restarted from two threads at once both come back."""
        manager = ServiceManager()
        service1 = MockCrashingService()
        service2 = MockCrashingService()
        manager.register("svc1", service1)
        manager.register("svc2", service2)

        with manager.borrow("svc1"), manager.borrow("svc2"):
            assert service1.ran.wait(WAIT) and service2.ran.wait(WAIT)
            service1.ran.clear()
            service2.ran.clear()

            threads = [threading.Thread(target=svc.restart) for svc in (service1, service2)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(WAIT)

            assert not any(thread.is_alive() for thread in threads), "restart deadlocked"
            assert service1.ran.wait(WAIT) and service2.ran.wait(WAIT)
            assert service1.stop_called >= 1 and service2.stop_called >= 1

        for svc in (service1, service2):
            svc.await_stopped()
            svc.shutdown()


class TestStatePreservation:
    """Test state preservation across service restarts"""

    def test_print_state_preserved_in_history_db(self, tmp_path):
        """A print recorded before a restart is read back by the next instance."""
        from web.service.history import PrintHistory

        db_path = str(tmp_path / "history.db")
        row_id = PrintHistory(db_path).record_start("test.gcode")

        entries = PrintHistory(db_path).list_entries(limit=10)

        assert [(e["id"], e["filename"], e["status"]) for e in entries] == [(row_id, "test.gcode", "started")]


class TestDatabaseCorruptionRecovery:
    """Test graceful degradation on database corruption"""

    def test_history_db_corruption_is_set_aside_and_history_continues(self, tmp_path):
        """A history.db that is not SQLite is kept aside and a fresh database takes over."""
        from web.service.history import PrintHistory

        db_path = tmp_path / "history.db"
        garbage = b"CORRUPTED DATA NOT A SQLITE FILE" * 200
        db_path.write_bytes(garbage)

        history = PrintHistory(str(db_path))
        history.record_start("after-corruption.gcode")

        assert [e["filename"] for e in history.get_history()] == ["after-corruption.gcode"]
        (kept,) = [p for p in tmp_path.iterdir() if ".corrupt-" in p.name and not p.name.endswith(("-wal", "-shm"))]
        assert kept.read_bytes() == garbage

    def test_filament_db_corruption_recreates_schema(self, tmp_path):
        """Corrupted filament.db recreates schema"""
        from web.service.filament import FilamentStore

        db_path = tmp_path / "filaments.db"
        db_path.write_bytes(b"CORRUPTED")

        store = FilamentStore(str(db_path))

        assert isinstance(store.list_all(), list)
        assert store.create({"name": "after", "material": "PLA"})["name"] == "after"


class TestServiceDependencyFailure:
    """Test service behavior when dependencies fail"""

    def test_pppp_offline_video_service_handles_gracefully(self):
        """VideoQueue handles PPPP service being offline"""
        from web.service.video import VideoQueue

        vq = VideoQueue()
        try:
            vq.pppp = SimpleNamespace(connected=False)

            # Calls to api_* should return False, not crash
            assert vq.api_start_live() is False
        finally:
            vq.shutdown()


class TestErrorLogging:
    """Test that crashes are properly logged"""

    def test_service_crash_logged(self, caplog):
        """Service crash exception is logged"""
        service = MockCrashingService(crash_on_run=True)
        try:
            service.start()
            assert service.ran.wait(WAIT)
        finally:
            _shutdown_service(service)  # returns after the crash was handled and logged

        assert "Simulated crash in worker_run" in caplog.text
