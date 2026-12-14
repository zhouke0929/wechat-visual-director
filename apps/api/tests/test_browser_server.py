"""Exercise browser fixture startup without depending on the OS port allocator."""

from socket import socket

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
