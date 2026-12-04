import socket
import threading
from collections.abc import Generator
from types import SimpleNamespace
from typing import Any

import pytest
import requests

import pytest_httpserver.httpserver as httpserver_module
from pytest_httpserver.httpserver import HTTPServer
from pytest_httpserver.httpserver import HTTPServerError


@pytest.fixture
def httpserver() -> Generator[HTTPServer, None, None]:
    server = HTTPServer(startup_timeout=10)
    server.start()
    yield server
    server.clear()
    if server.is_running():
        server.stop()


def test_httpserver_readiness(httpserver: HTTPServer):
    assert httpserver.startup_timeout == 10
    httpserver.expect_request("/").respond_with_data("Hello, world!")
    resp = requests.get(httpserver.url_for("/"))
    assert resp.status_code == 200
    assert resp.text == "Hello, world!"


class RecordingHTTPServer(HTTPServer):
    """HTTPServer subclass that records wait_for_server_ready() calls."""

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.wait_for_ready_call_count = 0
        self.readiness_pending_before_wait: list[bool] = []
        self.readiness_pending_after_wait: list[bool] = []

    def wait_for_server_ready(self) -> None:
        self.wait_for_ready_call_count += 1
        self.readiness_pending_before_wait.append(self._readiness_check_pending)
        super().wait_for_server_ready()
        self.readiness_pending_after_wait.append(self._readiness_check_pending)


@pytest.fixture
def recording_server_with_timeout() -> Generator[RecordingHTTPServer]:
    with RecordingHTTPServer(startup_timeout=10) as server:
        yield server


@pytest.fixture
def recording_server_without_timeout() -> Generator[RecordingHTTPServer]:
    with RecordingHTTPServer() as server:
        yield server


def test_wait_for_server_ready_called_with_timeout(
    recording_server_with_timeout: RecordingHTTPServer,
) -> None:
    assert recording_server_with_timeout.wait_for_ready_call_count == 1
    assert recording_server_with_timeout.readiness_pending_before_wait == [True]
    assert recording_server_with_timeout.readiness_pending_after_wait == [False]


def test_wait_for_server_ready_called_without_timeout(
    recording_server_without_timeout: RecordingHTTPServer,
) -> None:
    assert recording_server_without_timeout.wait_for_ready_call_count == 1
    assert recording_server_without_timeout.readiness_pending_before_wait == [False]
    assert recording_server_without_timeout.readiness_pending_after_wait == [False]


def test_wait_for_server_ready_called_each_start_stop_cycle() -> None:
    server = RecordingHTTPServer(startup_timeout=5)
    try:
        for i in range(3):
            server.start()
            assert server.wait_for_ready_call_count == i + 1
            server.clear()
            server.stop()
    finally:
        if server.is_running():
            server.clear()
            server.stop()

    assert server.readiness_pending_before_wait == [True, True, True]
    assert server.readiness_pending_after_wait == [False, False, False]


def test_double_start_does_not_poison_readiness_flag() -> None:
    server = HTTPServer(startup_timeout=5)
    server.start()
    try:
        with pytest.raises(HTTPServerError, match="already running"):
            server.start()

        assert server._readiness_check_pending is False  # noqa: SLF001

        server.expect_request("/test").respond_with_data("normal response")
        resp = requests.get(server.url_for("/test"))
        assert resp.status_code == 200
        assert resp.text == "normal response"
    finally:
        server.clear()
        if server.is_running():
            server.stop()


class FailingReadinessServer(HTTPServer):
    """HTTPServer subclass whose readiness check always fails."""

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)

    def wait_for_server_ready(self) -> None:
        raise HTTPServerError("Simulated readiness failure")


def test_readiness_failure_stops_server() -> None:
    server = FailingReadinessServer(startup_timeout=5)
    with pytest.raises(HTTPServerError, match="Simulated readiness failure"):
        server.start()

    assert not server.is_running()


@pytest.mark.parametrize("cleanup_fails", [False, True])
def test_thread_start_failure_releases_server(monkeypatch: pytest.MonkeyPatch, *, cleanup_fails: bool) -> None:
    server = HTTPServer(host="127.0.0.1")
    startup_error = RuntimeError("Simulated thread start failure")
    cleanup_error = RuntimeError("Simulated server close failure")
    started_server_close = None

    class FailingThread(threading.Thread):
        def start(self) -> None:
            nonlocal started_server_close
            started_server = server.server
            assert started_server is not None
            started_server_close = started_server.server_close

            if cleanup_fails:

                def close_then_fail() -> None:
                    started_server_close()
                    raise cleanup_error

                monkeypatch.setattr(started_server, "server_close", close_then_fail)
            raise startup_error

    monkeypatch.setattr(httpserver_module, "threading", SimpleNamespace(Thread=FailingThread))

    try:
        with pytest.raises(RuntimeError, match="Simulated thread start failure") as exc:
            server.start()

        assert exc.value is startup_error
        assert exc.value.__cause__ is (cleanup_error if cleanup_fails else None)
        assert not server.is_running()
        assert server.server is None
        assert server.server_thread is None
        with socket.socket() as probe:
            probe.bind((server.host, server.port))
    finally:
        if server.server is not None and started_server_close is not None:
            started_server_close()
            server.server = None
            server.server_thread = None
