"""Loopback-only Uvicorn fixture for isolated Workbench browser tests."""

import asyncio
import secrets
import sys
import threading
import time
from contextlib import contextmanager
from socket import socket

import uvicorn


@contextmanager
def _browser_listener():
    # Windows can assign 6000 or 6566 to port 0. If outside the dynamic
    # range, retry there explicitly rather than relaxing browser protections.
    for attempt in range(32):
        with socket() as listener:
            port = 0 if attempt == 0 else 49152 + secrets.randbelow(16384)
            try:
                listener.bind(("127.0.0.1", port))
            except OSError:
                continue
            if listener.getsockname()[1] >= 49152:
                yield listener
                return
    raise RuntimeError("Cannot reserve a high loopback port for the browser test")


@contextmanager
def browser_server(app):
    with _browser_listener() as listener:
        host, port = listener.getsockname()
        server = uvicorn.Server(uvicorn.Config(app, host=host, port=port, log_level="warning"))

        def serve():
            if sys.platform == "win32":
                # A reset during Proactor transport shutdown can skip the
                # server detach and hang wait_closed() on Python 3.12. Use a
                # socket-only loop here; Playwright still needs subprocess support.
                with asyncio.Runner(loop_factory=asyncio.SelectorEventLoop) as runner:
                    runner.run(server.serve(sockets=[listener]))
            else:
                server.run(sockets=[listener])

        # Hand off the bound socket itself. Probing a port and rebinding races
        # both parallel tests and other applications on the same machine.
        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        try:
            deadline = time.monotonic() + 15
            while not server.started:
                if not thread.is_alive() or time.monotonic() >= deadline:
                    raise RuntimeError("Browser test server did not start")
                time.sleep(0.05)
            yield f"http://{host}:{port}"
        finally:
            server.should_exit = True
            thread.join(timeout=10)
            if thread.is_alive():
                raise RuntimeError("Browser test server did not stop")
