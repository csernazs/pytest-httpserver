from multiprocessing.pool import ThreadPool

import httpx
import pytest

from pytest_httpserver import BlockingHTTPServer
from pytest_httpserver import HTTPServer
from pytest_httpserver.hypercorn_support import is_hypercorn_available

pytestmark = [
    pytest.mark.ssl,
    pytest.mark.skipif(
        not is_hypercorn_available(),
        reason="http2 extra (hypercorn/trustme) is not installed",
    ),
]


@pytest.fixture
def http2_server():
    server = HTTPServer(host="localhost", port=0, backend="hypercorn", protocol="http/2")
    server.start()
    yield server
    if server.is_running():
        server.stop()


def test_http2_json_response(http2_server: HTTPServer):
    http2_server.expect_request("/foobar").respond_with_json({"foo": "bar"})

    ctx = http2_server.client_ssl_context
    assert ctx is not None
    with httpx.Client(http2=True, verify=ctx) as client:
        response = client.get(http2_server.url_for("/foobar"))

    assert response.http_version == "HTTP/2"
    assert response.status_code == 200
    assert response.json() == {"foo": "bar"}


def test_http2_matchers_work(http2_server: HTTPServer):
    http2_server.expect_request("/post", method="POST", json={"id": 12, "name": "foo"}).respond_with_json({"ok": True})

    ctx = http2_server.client_ssl_context
    assert ctx is not None
    with httpx.Client(http2=True, verify=ctx) as client:
        response = client.post(http2_server.url_for("/post"), json={"id": 12, "name": "foo"})

    assert response.http_version == "HTTP/2"
    assert response.json() == {"ok": True}


def test_hypercorn_http1_cleartext():
    server = HTTPServer(host="localhost", port=0, backend="hypercorn", protocol="http/1.1")
    server.start()
    try:
        server.expect_request("/foobar").respond_with_data("hello")
        with httpx.Client(http2=False) as client:
            response = client.get(server.url_for("/foobar"))
        assert response.http_version == "HTTP/1.1"
        assert response.text == "hello"
    finally:
        if server.is_running():
            server.stop()


def test_blocking_http2():
    server = BlockingHTTPServer(host="localhost", port=0, backend="hypercorn", protocol="http/2")
    server.start()
    try:

        def send_request() -> None:
            with httpx.Client(http2=True, verify=server.client_ssl_context) as client:
                client.get(server.url_for("/my/path"))

        with ThreadPool(1) as pool:
            async_result = pool.apply_async(send_request)
            handler = server.assert_request(uri="/my/path")
            handler.respond_with_json({"answer": 42})
            async_result.get(timeout=10)

        assert server.log[-1][1].json == {"answer": 42}
    finally:
        if server.is_running():
            server.stop()
