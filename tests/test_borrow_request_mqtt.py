"""runtime.borrow_request_mqtt(): the route-side borrow that never yields None (T-07.6-04)."""

import contextlib
from types import SimpleNamespace

import pytest

import web
from web import runtime
from web.lib.service import ServiceUnavailableError


@pytest.fixture
def services(monkeypatch):
    state = {"svc": None}

    @contextlib.contextmanager
    def borrow(name, timeout=None):
        yield state["svc"]

    monkeypatch.setattr(web.app, "svc", SimpleNamespace(borrow=borrow, svcs={}))
    return state


def test_the_service_is_yielded(services):
    services["svc"] = queue = object()
    with runtime.borrow_request_mqtt(0) as mqtt:
        assert mqtt is queue


def test_no_service_is_a_503_inside_and_outside_a_request(services):
    with pytest.raises(ServiceUnavailableError), runtime.borrow_request_mqtt(0):
        pass
    with web.app.test_request_context(), pytest.raises(ServiceUnavailableError), runtime.borrow_request_mqtt(0):
        pass
