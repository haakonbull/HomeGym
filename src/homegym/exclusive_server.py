"""The loopback HTTP server both local pages run on: one that owns its port.

The session view (``webview``) and the workout editor (``edit``) each serve a
fixed port. A page that answers there must be the one this program started, so
no second server may bind the port while the first still serves it.
"""

from __future__ import annotations

import socket
import time
from http.server import ThreadingHTTPServer


def read_in_time(handler, size: int, seconds: float) -> bytes:
    """The next ``size`` bytes of the request's body, or fewer when the client
    stops sending. ``TimeoutError`` when they have not all come in
    ``seconds``: for the whole body, so a client that sends a byte now and
    then cannot hold the thread."""
    deadline = time.monotonic() + seconds
    before = handler.connection.gettimeout()
    parts: list[bytes] = []
    while size > 0:
        left = deadline - time.monotonic()
        if left <= 0:
            raise TimeoutError("the body did not arrive in time")
        handler.connection.settimeout(left)
        part = handler.rfile.read1(min(size, 65536))
        if not part:
            break
        parts.append(part)
        size -= len(part)
    handler.connection.settimeout(before)
    return b"".join(parts)


class ExclusiveServer(ThreadingHTTPServer):
    """A server that owns its port alone. ``HTTPServer`` asks for
    ``SO_REUSEADDR``, and on Windows that lets another program bind a port
    this one still serves, so two servers could both answer on it."""

    # Where there is no exclusive bind, SO_REUSEADDR stays on, so a restart
    # within a minute does not fail on a port left in TIME_WAIT.
    allow_reuse_address = not hasattr(socket, "SO_EXCLUSIVEADDRUSE")

    def server_bind(self) -> None:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()
