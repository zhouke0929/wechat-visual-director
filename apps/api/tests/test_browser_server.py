"""Exercise the browser fixture's listener and shutdown without starting Chromium."""

import asyncio
import struct
import sys
from socket import SO_LINGER, SOL_SOCKET, create_connection, socket
from urllib.parse import urlsplit

import httpx
import pytest
from fastapi import FastAPI

import browser_server


@pytest.mark.parametrize("restricted", [6000, 6566])
def test_reject_low_port_and_hand_reserved_socket_to_uvicorn(monkeypatch, restricted):
    listeners = []

    class LowPort(socket):
        def getsockname(self):
            return "127.0.0.1", restricted

    def allocate():
        # Simulate a restricted first assignment without binding that port.
        listener = socket() if listeners else LowPort()
        listeners.append(listener)
        return listener

    monkeypatch.setattr(browser_server, "socket", allocate)
    app = FastAPI()

    @app.get("/")
    def ping():
        return {"ready": True}

    with browser_server.browser_server(app) as origin:
        assert len(listeners) > 1
        assert all(s.fileno() == -1 for s in listeners[:-1])
        host, port = listeners[-1].getsockname()
        assert host == "127.0.0.1" and port >= 49152
        assert origin == f"http://{host}:{port}"
        assert httpx.get(origin, trust_env=False).json() == {"ready": True}
    assert listeners[-1].fileno() == -1


def test_browser_disconnect_releases_server_even_if_test_fails():
    app = FastAPI()
    loops = []

    @app.get("/")
    async def ping():
        loops.append(asyncio.get_running_loop())
        return {"ready": True}

    with pytest.raises(AssertionError, match="original page assertion"):
        with browser_server.browser_server(app) as origin:
            address = ("127.0.0.1", urlsplit(origin).port)
            # Reset a keep-alive connection like a browser closing a page mid-response.
            with create_connection(address, timeout=3) as client:
                layout = "HH" if sys.platform == "win32" else "ii"
                client.setsockopt(SOL_SOCKET, SO_LINGER, struct.pack(layout, 1, 0))
                client.sendall(b"GET / HTTP/1.1\r\nHost: localhost\r\n\r\n")
                assert client.recv(1) == b"H"
            assert httpx.get(origin, trust_env=False).json() == {"ready": True}
            raise AssertionError("original page assertion")

    assert len(loops) == 2 and loops[0] is loops[1]
    assert loops[0].is_closed()
    if sys.platform == "win32":
        # The Proactor shutdown race is intermittent, so pin the thread-local fix.
        assert isinstance(loops[0], asyncio.SelectorEventLoop)
