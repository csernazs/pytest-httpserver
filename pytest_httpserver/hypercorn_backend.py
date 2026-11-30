from __future__ import annotations

import asyncio
import ipaddress
import socket
import ssl
import tempfile
import threading
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable
    from collections.abc import Iterable

import trustme
from hypercorn.asyncio.run import worker_serve
from hypercorn.config import Config
from hypercorn.config import Sockets
from hypercorn.utils import wrap_app


class HypercornBackend:
    """
    HTTP/1.1 and HTTP/2 backend backed by Hypercorn.

    This runs the existing Werkzeug WSGI application (produced by
    ``werkzeug.Request.application``) unchanged, so the public API (werkzeug
    ``Request``/``Response`` objects, matchers, responders) is fully preserved.
    Only the transport layer is replaced.

    For ``protocol="http/2"`` TLS is mandatory. When no ``certfile``/``keyfile``
    is supplied, a self-signed certificate is generated on the fly with
    ``trustme`` and exposed via :py:attr:`client_ssl_context` so test clients can
    verify the connection. ``protocol="http/1.1"`` may run cleartext.
    """

    def __init__(
        self,
        wsgi_app: Callable[[dict, Callable], Iterable[bytes]],
        *,
        host: str,
        port: int,
        protocol: str = "http/1.1",
        ssl_context: ssl.SSLContext | None = None,
        certfile: str | None = None,
        keyfile: str | None = None,
        ca_certs: str | None = None,
        keyfile_password: str | None = None,
    ) -> None:
        self.wsgi_app = wsgi_app
        self.host = host
        self.port = port
        self.protocol = protocol
        self.ssl_context = ssl_context
        self.certfile = certfile
        self.keyfile = keyfile
        self.ca_certs = ca_certs
        self.keyfile_password = keyfile_password

        self.thread: threading.Thread | None = None
        self.loop: asyncio.AbstractEventLoop | None = None
        self._stop_event: asyncio.Event | None = None
        self._sock: socket.socket | None = None
        self._tmpdir: tempfile.TemporaryDirectory[str] | None = None
        self.client_ssl_context: ssl.SSLContext | None = None

    def start(self) -> None:

        if self.ssl_context is not None and self.certfile is None:
            raise RuntimeError(
                "backend='hypercorn' does not accept an ssl_context object; "
                "pass certfile/keyfile instead, or omit them to use trustme auto-TLS."
            )

        config = Config()
        config.alpn_protocols = ["h2", "http/1.1"] if self.protocol == "http/2" else ["http/1.1"]

        need_tls = self.protocol == "http/2" or self.certfile is not None

        if need_tls:
            self._setup_tls(config)
        else:
            config.certfile = None
            config.keyfile = None

        # Create the listening socket ourselves so we learn the ephemeral port
        # (mirrors werkzeug's make_server behaviour).
        self._sock = _create_listening_socket(self.host, self.port)
        self.port = self._sock.getsockname()[1]
        self._sock.setblocking(False)  # noqa: FBT003
        config.bind = [_format_bind(self.host, self.port)]

        if need_tls:
            sockets = Sockets(secure_sockets=[self._sock], insecure_sockets=[], quic_sockets=[])
        else:
            sockets = Sockets(secure_sockets=[], insecure_sockets=[self._sock], quic_sockets=[])

        app_wrapper = wrap_app(self.wsgi_app, config.wsgi_max_body_size, "wsgi")

        self._stop_event = asyncio.Event()
        stop_event = self._stop_event

        def target() -> None:
            self.loop = asyncio.new_event_loop()
            asyncio.set_event_loop(self.loop)

            async def shutdown_trigger() -> None:
                await stop_event.wait()

            self.loop.run_until_complete(
                worker_serve(app_wrapper, config, sockets=sockets, shutdown_trigger=shutdown_trigger)
            )
            self.loop.close()

        self.thread = threading.Thread(target=target, daemon=True)
        self.thread.start()

    def _setup_tls(self, config: Config) -> None:
        if self.certfile is None or self.keyfile is None:
            ca = trustme.CA()
            server_cert = ca.issue_cert(self.host)
            self._tmpdir = tempfile.TemporaryDirectory()
            directory = Path(self._tmpdir.name)
            cert_path = directory / "server.crt"
            key_path = directory / "server.key"
            ca_path = directory / "ca.pem"
            server_cert.cert_chain_pems[0].write_to_path(str(cert_path))
            server_cert.private_key_pem.write_to_path(str(key_path))
            ca.cert_pem.write_to_path(str(ca_path))
            self.certfile = str(cert_path)
            self.keyfile = str(key_path)

            client_ctx = ssl.create_default_context()
            client_ctx.load_verify_locations(str(ca_path))
            self.client_ssl_context = client_ctx

            server_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            server_ctx.load_cert_chain(str(cert_path), str(key_path))
            self.ssl_context = server_ctx
        else:
            client_ctx = ssl.create_default_context()
            if self.ca_certs:
                client_ctx.load_verify_locations(self.ca_certs)
            self.client_ssl_context = client_ctx

            server_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            server_ctx.load_cert_chain(self.certfile, self.keyfile, self.keyfile_password)
            self.ssl_context = server_ctx

        config.certfile = self.certfile
        config.keyfile = self.keyfile
        config.keyfile_password = self.keyfile_password
        if self.ca_certs:
            config.ca_certs = self.ca_certs

    def stop(self) -> None:
        if self.loop is not None and self._stop_event is not None:
            self.loop.call_soon_threadsafe(self._stop_event.set)
        if self.thread is not None:
            self.thread.join()
        if self._sock is not None:
            self._sock.close()
            self._sock = None
        if self._tmpdir is not None:
            self._tmpdir.cleanup()
            self._tmpdir = None


def _create_listening_socket(host: str, port: int) -> socket.socket:
    try:
        ipaddress.IPv6Address(host)
        sock = socket.socket(socket.AF_INET6, socket.SOCK_STREAM)
    except ValueError:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind((host, port))
    sock.listen(128)
    return sock


def _format_bind(host: str, port: int) -> str:
    try:
        ipaddress.IPv6Address(host)
    except ValueError:
        return f"{host}:{port}"
    else:
        return f"[{host}]:{port}"
